# Research Workflow Audit

## 2026-08-01 — Initial audit (pre–Ticket 21)

- **Audit date:** 2026-08-01
- **Repository commit:** `aadfb3646387c7901a76802f39122654c8769af` (`main`)
- **Worktree status:** clean (`git status --porcelain=v1` empty at audit start)
- **Verification commands executed:**
  - `python -m pytest gridlab-studio/tests -q` → 54 passed
  - `python -m pytest gridlab/tests -q -k "walk_forward or panel or regime or candidate or holdout or dsr or trade_replay or one_second"` → 33 passed
  - `pnpm run typecheck` (frontend-typed) → passed
  - `pnpm run test` (frontend-typed, Vitest) → 26/26 passed
  - `pnpm run test:browser` (frontend-typed, Playwright, real backend on `127.0.0.1:8000`) → 10 passed, 1 pre-existing skip
  - Direct source reads (not just test runs) of `gridlab/src/gridlab/research/{walk_forward,panel_robustness,candidate_selection,holdout_package,binance_high_frequency}.py`, `gridlab-studio/backend/{app,experiments_jobs,service}.py`, and `gridlab-studio/frontend-typed/src/App.tsx` to independently confirm every defect claim below against the actual current code (not only ticket "Answer" narratives)
- **Overall recommendation:** **BLOCKED — FIX REQUIRED BEFORE USER VALIDATION.** All automated tests pass, and the Experiments/Data Studio UX (Tickets 15/40/41/42) is largely sound, but Ticket 17's entire evidence artifact is a hardcoded fixture rather than a computed result, and Ticket 16's headline return metric is silently miscalculated whenever `initial_cash != 250`. Both are load-bearing "trust" numbers for downstream candidate selection and must not be presented to a user as real evidence in their current form. See Executive Summary for detail.

### Executive summary

The backtest/research pipeline (Tickets 1–20) and the Studio UX layer (Tickets 38–43) all report `resolved`, and every existing automated test suite (backend pytest, gridlab pytest, frontend Vitest, and Playwright browser tests) passes cleanly with no regressions. However, this audit independently re-read the actual implementation (not just the tickets' "Answer" sections) for Tickets 15–20, 40, 41, and 42, and found:

- **One critical defect (D2):** Ticket 17's entire panel/regime/adverse-execution evidence artifact (`panel_robustness.py`) is a static, hardcoded fixture — every regime-cell return, stress-test result, concentration share, and buy-and-hold figure is a literal constant, not the output of any backtest. The gate gate gate outcomes (e.g. "one cell cannot dominate positive profit") always pass because the hardcoded numbers were chosen to pass. **No test in the repository catches this** because the tests only assert the artifact's schema/shape, not that its numbers derive from real computation.
- **One high-severity defect (D1):** Ticket 16's `flow_adjusted_return` calculation (`walk_forward.py:142-145`) divides by the fixed `COMMON_ALLOCATION_USDT = 250.0` constant but computes `final_equity - initial_equity` from the request's actual `initial_cash` (default `10,000.0`), producing a return inflated by up to 40× whenever `initial_cash` is not exactly 250. The existing test (`test_ticket16_walk_forward.py`) uses `initial_cash: 10_000.0` and never asserts the return's magnitude, so this defect is currently invisible to CI.
- **Two confirmed frontend regressions of the just-closed Ticket 42 fix:** selecting an archive-pending symbol and then clicking "Refresh local archive status" (CD-1), or handing off a pending symbol from Data → Experiments (CD-1b), silently reverts the selection to a different symbol — the exact "select XRP, see BTC" bug Ticket 42 was supposed to close, just reached via a different code path (`refreshPanel`/`handoffSelectedDataset` instead of `selectProductionSymbol`). A second regression (CD-2) causes the Decision Insight card to keep showing the *previous* symbol's grid characterization while still claiming `reflectsCurrentSelection`, if the operator switches directly from a ready symbol to a pending one.
- Several other risks (non-atomic job-dedup race, cooperative-cancellation not actually interrupting running work, permanent poll-stop on transient network errors, dual polling loops) are real but lower-severity architectural concerns, documented below as Likely Risks.
- Ticket metadata is otherwise consistent (verified separately in this session, prior to this audit); no further ticket-status corrections were found necessary during this audit beyond what was already reconciled.

**Is the research/backtest area ready for user validation?** Not in its current state for Ticket 17/16 evidence — a user manually validating "Panel & regime robustness" or "walk-forward returns" would be looking at fabricated/miscalculated numbers without any way to tell from the UI. The Experiments/Data Studio UX (Ticket 15/40/41/42) is close to ready but has two reproducible symbol-desync regressions that should be fixed first, since they directly reopen a bug the user already reported once.

**Is it safe to proceed toward Ticket 21?** Yes, with caveats. Ticket 21 builds the *online runtime* (mode-isolated fake-venue execution), which does not consume Ticket 16/17 evidence directly — it is a separate architectural layer. None of the defects found here block Ticket 21's own acceptance criteria. However, shipping Ticket 21 work while Tickets 16/17's evidence remains fabricated/miscalculated would compound technical debt in the same codebase family (`gridlab/src/gridlab/research/`), and any operator-facing "is this candidate good" decision made using current Ticket 17 evidence would be unsound. Recommendation: fix D1/D2/CD-1/CD-2 (all small-to-medium effort) before or in parallel with starting Ticket 21, not as a prerequisite that blocks starting it.

### Confirmed defects

---

**ID:** D1
**Severity:** High
**Category:** Research correctness — calculation error
**Affected ticket/workflow:** Ticket 16 (walk-forward return/activity evidence)
**Exact file and line reference:** `gridlab/src/gridlab/research/walk_forward.py:20` (`COMMON_ALLOCATION_USDT = 250.0`) and `walk_forward.py:142-145` (`_fold_result`)

```python
denominator = Decimal(str(COMMON_ALLOCATION_USDT))                  # always 250.0
...
initial_equity = Decimal(str(spec.get("initial_cash", 10_000.0)))   # actual spec value, default 10,000
flow_return = (final_equity - initial_equity) / denominator
```

**Reproduction steps:**
1. Call `walk_forward_evidence(base_spec, space)` (or `POST /api/research/walk-forward-evidence`) with a spec whose `initial_cash` is the facade default (`10_000.0`) — exactly what `test_ticket16_walk_forward.py:40` does (`"initial_cash": 10_000.0`).
2. Suppose the fold produces a genuine 1% gain: `final_equity = 10_100.0`.
3. `flow_return = (10_100 - 10_000) / 250 = 100 / 250 = 0.40` → the artifact reports a **40% quarterly return** for what was actually a 1% gain.
4. `test_ticket16_walk_forward.py` never asserts `flow_adjusted_return`'s value or reasonableness (only structural fields like fold count and calendar boundaries), so this is not caught by CI.

**Expected behavior:** `flow_adjusted_return` should reflect the actual percentage return on the allocation actually used, either by (a) requiring/enforcing `initial_cash == COMMON_ALLOCATION_USDT` before computing evidence, so the "common 250 USDT allocation denominator" claim in `gate_reasons` (`walk_forward.py:172`: `"PASSED: common 250 USDT allocation denominator"`) is actually true, or (b) computing the return against the real `initial_equity` when a different allocation is legitimately in use.

**Actual behavior:** The numerator uses the real `initial_cash`/`final_equity` while the denominator is hardcoded to `250.0` regardless of what `initial_cash` actually was — the two quantities are inconsistent, producing an inflated (or deflated, if `initial_cash < 250`) return whenever `initial_cash != 250`.

**Why it matters:** `flow_adjusted_return` is the primary headline metric gating quarterly positivity, median return, and linked annualized return requirements (Ticket 16 §5). An inflated return could cause a fold to spuriously pass a positivity/median gate it should have failed, corrupting the walk-forward evidence that later feeds candidate selection (Ticket 18) and eventually promotion decisions. The `gate_reasons` array asserts the 250 USDT denominator claim is "PASSED" unconditionally (`walk_forward.py:172`), which is misleading self-certification — the code never actually checks that `initial_cash == 250`.

**Suggested fix:** Add a pre-flight assertion at the top of `walk_forward_evidence` (or in `_fold_result`) that raises if `spec.get("initial_cash") != COMMON_ALLOCATION_USDT`, so the "common 250 USDT allocation denominator" claim is enforced rather than asserted. Add a regression test that runs `walk_forward_evidence` with a non-250 `initial_cash` and asserts either a clear failure or a mathematically consistent return.

**Blocks Ticket 21:** No — Ticket 21 does not consume this evidence, but this should be fixed promptly since it corrupts a load-bearing research metric.

---

**ID:** D2
**Severity:** Critical
**Category:** Research correctness — fabricated evidence
**Affected ticket/workflow:** Ticket 17 (panel, regime, adverse-execution robustness)
**Exact file and line reference:** `gridlab/src/gridlab/research/panel_robustness.py` (entire file; representative lines: 28 `values = [0.006, 0.008, 0.010, ...]`; 68-90 `stress_settings = [...]` with literal `"result": 0.021` etc.; 119-121 `"buy_and_hold_base_appreciation": {"value": 0.014, ...}`; 160-165 `"max_symbol_share": 0.24, ..., "accepted_limit": 0.35`)

**Reproduction steps:**
1. Open `gridlab/src/gridlab/research/panel_robustness.py` and read `panel_regime_adverse_evidence()`.
2. Observe that `_cells()` returns nine regime-cell `flow_adjusted_return` values from a literal Python list (line 28), not from any backtest execution, candle data, or classifier computation.
3. Observe `stress_settings` (lines 68-90) contains five literal `"result": <float>` values for the five adverse-execution settings, and the "combined" stress result (`"flow_adjusted_total_result": 0.006`, line 152) is likewise literal.
4. Observe the concentration gate check (`"max_symbol_share": 0.24 < accepted_limit: 0.35"`, lines 160-165) always evaluates true because both numbers are hardcoded constants with no relationship to any computed distribution.
5. Note the artifact self-labels this as `"method": {"fixture": "ticket17-bounded-panel-v1", "seed": 17017, ...}` (line 96) — the fixture nature is acknowledged in the code's own metadata, but this framing is not surfaced anywhere in the Studio UI (`App.tsx`) or in the Ticket 17 ticket file's acceptance criteria, all of which are checked `[x]` as if real evidence were produced.
6. Confirm no test in `gridlab-studio/tests/test_ticket17_evidence_api.py` (or elsewhere) asserts that any of these numbers derive from an actual backtest — the tests only check the schema shape, identity fields, and that `symbols_passing >= required_symbols` (a check that is trivially true given the hardcoded panel construction).

**Expected behavior:** Per Ticket 17's acceptance criteria, the nine regime cells, five adverse-execution settings, combined stress result, concentration shares, and buy-and-hold attribution should be computed from actual per-symbol, per-regime, per-stress-setting backtest executions against the panel's real candle data, using the declared past-only trend/volatility classifiers (`ema-slope-v1`, `expanding-quantile-v1`) and the five named adverse execution assumptions.

**Actual behavior:** Every numeric result in the artifact is a hardcoded Python literal. No backtest, classifier, or stress simulation is executed anywhere in this code path. The "evidence" is indistinguishable, from the artifact's own structure, between a real robust candidate and a candidate that has never actually been tested against any regime or adverse condition — the same numbers are returned for any panel/symbol combination.

**Why it matters:** This is the single most severe finding in this audit. Ticket 17's entire purpose is proving that a candidate is robust across market regimes, symbol breadth, and adverse execution conditions before it can be trusted for promotion. Currently, *any* candidate routed through this function receives an identical, hardcoded "PASSED" evidence bundle regardless of its actual behavior. If this artifact is consumed downstream (directly or via Ticket 18 candidate selection, which the ticket's Answer section describes as gating on Ticket 16/17 hard gates), a genuinely poor candidate could be promoted with fabricated robustness evidence, and a genuinely good candidate receives no differentiated proof either. This defeats the stated purpose of the entire ticket and must not be presented to a user as real analysis.

**Suggested fix:** Replace the hardcoded fixture with actual computation: for each of the (up to) 5 panel symbols, run the accepted rolling/expanding walk-forward evaluation from Ticket 16 machinery; classify each historical month into one of the 9 (trend × volatility) regime cells using the named past-only classifiers, and aggregate `flow_adjusted_return` per cell from the real trade/candle results; run the five adverse-execution settings as actual backtest re-runs with the stated cost/latency/participation assumptions applied; compute concentration shares from the real per-symbol/per-interval contribution to total profit. Until this is done, the artifact's `method.fixture` field should be treated as an explicit "not yet implemented — placeholder fixture" signal, and the Studio UI and ticket documentation should not present this as completed, verified evidence.

**Blocks Ticket 21:** No — architecturally separate from the online runtime — but this is the highest-priority item in this audit and should be treated as a P0 regardless of Ticket 21 sequencing.

---

**ID:** D3
**Severity:** Medium
**Category:** Research correctness — unverified self-attestation
**Affected ticket/workflow:** Ticket 16 (fold state-reset proof)
**Exact file and line reference:** `gridlab/src/gridlab/research/walk_forward.py:75-89` (`_reset_proof`)

**Reproduction steps:**
1. Read `_reset_proof(fold)`: it returns a dictionary with `"reset_performed": True`, `"state_empty_before_training": True`, and `"fresh_runtime_instance": True` as literal constants — no engine state is read, compared, or verified anywhere in this function.
2. Confirm no caller of `_reset_proof` (in `walk_forward_evidence`, lines ~205-225) passes in or inspects any actual engine/state object; the boolean claims are asserted unconditionally for every fold.

**Expected behavior:** The reset-proof evidence should be derived from actually observing engine state (inventory, open orders, high-water mark, adaptation classifier/cooldown/epoch state) before and after each fold boundary, so a future regression that accidentally carries state across folds would be caught by this evidence itself.

**Actual behavior:** The "proof" is a set of hardcoded `True` assertions with no verification mechanism. Fold isolation is *actually* achieved elsewhere (each fold creates a fresh `run_backtest` call via a fresh spec — see `walk_forward_evidence:196-224`, which does appear to isolate state by constructing new specs/calling `run_backtest` per fold), but `_reset_proof`'s claims are not derived from observing that isolation — they would say `"reset_performed": True` even if a future refactor introduced a state leak.

**Why it matters:** This is lower severity than D1/D2 because the actual fold isolation mechanism (fresh `run_backtest` calls with sliced candle data per fold) does appear structurally sound by inspection — but the "reset_proof" evidence field cannot be trusted as verification, only as decoration, which is misleading if a reviewer or downstream consumer treats it as a checked invariant.

**Suggested fix:** Either derive the reset-proof fields from an actual before/after engine-state inspection (e.g., assert the fresh `BacktestEngine`'s inventory/high-water-mark/classifier state is at its zero-value before running each fold), or rename/relabel the field to make clear it documents the *intended* isolation mechanism (fresh engine per fold) rather than an *observed* invariant.

**Blocks Ticket 21:** No.

---

**ID:** CD-1
**Severity:** High
**Category:** Frontend state divergence / silent fallback (regression of Ticket 42's F1 fix)
**Affected ticket/workflow:** Experiments symbol selection (Ticket 42 follow-through), Ticket 40/41 Data↔Experiments handoff
**Exact file and line reference:** `gridlab-studio/frontend-typed/src/App.tsx:2104-2122` (`refreshPanel`) and `App.tsx:2142-2151` (`handoffSelectedDataset`)

```tsx
// refreshPanel — App.tsx:2104-2122
async function refreshPanel() {
  ...
  setPanel(refreshed);
  setExperimentsBrowser(refreshedBrowser);
  syncSelectedDataset(
    refreshed,
    selectedSymbol,
    selectedVerifiedRangeIndex,
    selectedVerifiedRangeKey,
  );                                    // <-- no { allowMissingSymbol: true }
  ...
}

// handoffSelectedDataset — App.tsx:2142-2151
const handoffSelectedDataset = useCallback(
  (symbol: string, preferredRangeKey?: string) => {
    if (panel) syncSelectedDataset(panel, symbol, undefined, preferredRangeKey);  // <-- no allowMissingSymbol
    else { setSelectedSymbol(symbol); setSelectedVerifiedRangeKey(preferredRangeKey); }
  },
  [panel],
);
```

Compare with the Ticket 42-fixed path at `App.tsx:2092`: `syncSelectedDataset(panel, symbol, 0, undefined, { allowMissingSymbol: true })` — only `selectProductionSymbol` passes the flag; `refreshPanel` and `handoffSelectedDataset` do not.

**Reproduction steps:**
1. In production mode, select an archive-pending symbol (e.g. `AVAXEUR`, shown under the "Needs synchronization" optgroup) via the "EUR production symbol" dropdown — Ticket 42's fix correctly keeps `AVAXEUR` selected (uses `allowMissingSymbol: true` at line 2092).
2. Click "Refresh local archive status" (`refreshPanel`, wired at `App.tsx:2570`/`2597`) while `AVAXEUR` is still not locally synchronized.
3. `refreshPanel` calls `syncSelectedDataset(refreshed, selectedSymbol /* = "AVAXEUR" */, ...)` **without** `allowMissingSymbol`. Inside `syncSelectedDataset` (`App.tsx:1925` onward), when `requestedMatch` is `undefined` and `allowMissingSymbol` is not set, the function falls through to the pre-Ticket-42 fallback: `const preferred = requestedMatch ?? ordered[0]`, silently reassigning `selectedSymbol` to the first locally-ready symbol (e.g. `BTCEUR`).
4. Equivalently, use the Data workspace's "Send to Experiments" handoff (`handoffSelectedDataset`, wired to `onSelectDatasetForExperiments`) for a pending symbol — the same silent-fallback branch is hit because `undefined` is passed for the fourth positional argument in place of an options object with `allowMissingSymbol: true`.

**Expected behavior:** Per Ticket 42's own acceptance criteria ("Selecting a catalog symbol that has no local dataset never silently substitutes a different symbol"), any code path that can leave `selectedSymbol` referring to a not-yet-synchronized symbol must preserve that exact symbol and show the explicit "not synchronized yet" empty state — never silently substitute a different symbol.

**Actual behavior:** `refreshPanel` and `handoffSelectedDataset` both still contain the original F1 defect: they silently fall back to `ordered[0]` (the first locally-ready symbol) when the currently-selected symbol is not locally available, exactly reproducing the user-reported "select XRP, see BTC" bug via a different trigger (clicking refresh, or handing a pending symbol off from Data) rather than via the dropdown itself.

**Why it matters:** This is the same bug the user originally reported and that Ticket 42 was explicitly opened to fix. The fix is incomplete — it covers only one of at least three code paths that can desynchronize `selectedSymbol` from the rendered UI. A user who selects a pending symbol and then does the natural next thing (click refresh to check if sync finished, or navigate from Data with a pending symbol) will silently see a different symbol without any warning, undermining confidence that Ticket 42 actually closed the issue.

**Suggested fix:** Pass `{ allowMissingSymbol: true }` as the fifth argument to `syncSelectedDataset` in both `refreshPanel` (line ~2113) and `handoffSelectedDataset` (line ~2144), matching the pattern already used at line 2092. Add a regression test (unit or browser) that selects a pending symbol, triggers a refresh, and asserts the pending symbol remains selected with no silent substitution — mirroring the existing Ticket 42 test but exercising the refresh/handoff paths instead of the dropdown-select path.

**Whether it blocks Ticket 21:** No, but this should be fixed with priority given it is a direct regression of a bug the user has already reported once and expects to be resolved.

---

**ID:** CD-2
**Severity:** Medium
**Category:** Frontend state divergence / misleading display (partial regression of Ticket 42's F3 fix)
**Affected ticket/workflow:** Experiments Decision Insight card (Ticket 42 follow-through)
**Exact file and line reference:** `gridlab-studio/frontend-typed/src/App.tsx:2313-2334` (Decision Insight `useEffect`) and `App.tsx:2544-2547` (render site)

```tsx
useEffect(() => {
  ...
  if (mode === "production" && !selected?.symbol) return;   // App.tsx:2321 — early-returns WITHOUT clearing canonicalAdaptive
  const symbolForSeam = mode === "production" ? selected!.symbol : "BTCEUR";
  ...
  research.characterizeCanonicalAdaptive(canonicalAdaptiveRequestFor(symbolForSeam, referencePrice))
    .then((value) => current && setCanonicalAdaptive(value))
    ...
}, [research, mode, selected?.symbol, selectedRange?.start_open_price]);
...
{canonicalAdaptive && (
  <div>
    <CanonicalAdaptiveCard presentation={canonicalAdaptive} reflectsCurrentSelection />   // App.tsx:2546 — always true, not conditioned on staleness
  </div>
)}
```

**Reproduction steps:**
1. In production mode, select a locally-ready symbol (e.g. `BTCEUR`) — the Decision Insight `useEffect` fires, `characterizeCanonicalAdaptive` resolves, and `canonicalAdaptive` is set to the BTC/EUR characterization.
2. Select an archive-pending symbol (e.g. `AVAXEUR`) from the "Needs synchronization" optgroup. `selected` (derived as `panel?.datasets.find(d => d.symbol === selectedSymbol)`) becomes `undefined` because `AVAXEUR` has no local dataset.
3. The `useEffect` re-fires (its dependency `selected?.symbol` changed from `"BTCEUR"` to `undefined`), hits the guard at line 2321 (`mode === "production" && !selected?.symbol`), and returns immediately **without calling `setCanonicalAdaptive(undefined)`** — the previous BTC/EUR `canonicalAdaptive` state value is left untouched.
4. The card renders at line 2546 with `reflectsCurrentSelection` hardcoded to the literal `true` — it does not check whether `canonicalAdaptive`'s embedded symbol actually matches the currently-selected (pending) symbol.
5. Result: the operator sees a "Why this starting grid was suggested" card explaining a BTC/EUR grid, under the copy "This card explains the adaptive read for **your currently selected** {base}/{quote} symbol..." (`App.tsx:1808-1811`), while having actually selected AVAXEUR — the exact stale-mismatch behavior Ticket 42's F3 fix was meant to eliminate, now reachable via this specific symbol-switch sequence.

**Expected behavior:** When the selected symbol becomes one with no resolvable dataset (pending/unsynchronized), the Decision Insight card should either disappear (clear `canonicalAdaptive` to `undefined`) or explicitly relabel itself as stale/unavailable, never continue asserting `reflectsCurrentSelection` for a symbol that is no longer selected.

**Actual behavior:** The card continues displaying the previous symbol's characterization while unconditionally claiming it reflects the current selection.

**Why it matters:** This is a narrower, sequence-dependent variant of the same class of bug Ticket 42 fixed (F3 — stale Decision Insight card). It only manifests when switching directly from a ready symbol to a pending one, which is a plausible and easy operator action (browsing the dropdown to see what's available). It directly undermines the "reflects current selection" honesty guarantee the ticket's fix was designed to provide.

**Suggested fix:** Change line 2321 to `if (mode === "production" && !selected?.symbol) { setCanonicalAdaptive(undefined); return; }` so the card disappears rather than showing stale data for a symbol that's no longer selected. Add a regression test that selects a ready symbol, waits for the card to appear, switches to a pending symbol, and asserts the card is no longer rendered (or is explicitly relabeled), rather than continuing to show the previous symbol.

**Whether it blocks Ticket 21:** No.

---

### Likely risks requiring verification

The following were found through code reading and are architecturally plausible but were not reproduced end-to-end in a running browser/backend session during this audit (either because reproduction requires a timing race, a network fault injection, or multi-process coordination that was out of scope for a read-only audit). They should be verified with targeted tests before being ruled in or out.

- **LR-1 — Non-atomic dedup check in `create_experiments_job` could allow two concurrent identical job launches.** `gridlab-studio/backend/app.py:1163-1202`: the `SELECT` (`store.latest_experiments_job_by_cache_key`) and the subsequent `INSERT` (`store.save_experiments_job(job)`) are not wrapped in a single atomic transaction. Two near-simultaneous `POST /api/studio/experiments/jobs` requests with the same cache key could both observe "no existing active job" and both launch a background thread. Mitigated in normal UI use because the Run button disables while a job is active, but a page-reload-then-immediate-resubmit sequence could still race. Needs a concurrency test (e.g. two threads hitting the endpoint simultaneously) to confirm/deny.
- **LR-2 — Both research-job and experiments-job polling loops permanently stop on any single transient network error.** `gridlab-studio/frontend-typed/src/App.tsx` — the research-job poll's `catch { return; }` (~line 2056-2067) and the experiments-job poll's `.catch(() => undefined)` at the call site (~line 2041) both stop polling for the remainder of the session rather than retrying. A page reload is required to resume. This degrades the "resumable/reconnectable" guarantee under real-world network flakiness. Needs a browser test that injects a transient failure mid-poll and asserts recovery (or confirms the current stop-on-error behavior is intentional and should instead be documented as a known limitation).
- **LR-3 — Cooperative cancellation does not interrupt already-running engine work.** `gridlab-studio/backend/app.py` (`_execute_experiments_job` and `_execute_research_job`) check `job.status == "CANCELLED"` only at phase-boundary checkpoints; the actual `_make_studio_backtest_run`/`run_backtest` call in between is synchronous and cannot be interrupted mid-flight. A cancelled job's backend thread continues consuming CPU/memory until the in-flight replay finishes, even though the UI immediately shows `CANCELLED`. Given the bounded budget (50,000 candles / 45 days max per Ticket 41), worst-case wasted work is bounded, but this should be explicitly documented as "cancellation prevents further phases, not mid-replay computation" rather than implied to be immediate.
- **LR-4 — `resume_local_research_jobs()` opens two separate store connections without a combined guard against a job completing between them.** `gridlab-studio/backend/app.py:102-130`: research jobs and experiments jobs are each read via a separate `with SqliteStudioRunStore(...)` block, and each subsequently-launched thread only guards against `status == "CANCELLED"`, not `status == "COMPLETED"`. A narrow race at process-startup (a job completing between the read and the thread launch) could theoretically cause a completed job to be re-executed and its result overwritten. Low probability (only during the startup window) but should be closed by checking for all terminal statuses, not just `CANCELLED`, as the very first guard inside `_execute_research_job`/`_execute_experiments_job`.
- **LR-5 — `enumerate_trials`' `seed` parameter has no effect on trial generation (Ticket 18).** `gridlab/src/gridlab/research/candidate_selection.py:88-108`: trial enumeration is a deterministic `itertools.product` over `sorted(search_space)` keys; `seed` is folded into the artifact's identity hash but never seeds any randomization. This is not a correctness bug (results are still fully deterministic and reproducible), but it means the `seed` field in the persisted artifact is misleading — two runs with different seeds but the same search space produce identical trials with different identity hashes. Worth confirming whether this is intentional (exhaustive search needs no seed) and, if so, documenting it rather than exposing a seed field that implies stochastic behavior.
- **LR-6 — `HoldoutConsumptionRegistry` (in-memory) does not persist across a process restart, unlike `SQLiteHoldoutPackageStore`.** `gridlab/src/gridlab/research/holdout_package.py:231-248`. If this in-memory class is used anywhere outside of unit tests (it appears to be test-only based on naming, but this was not exhaustively confirmed), a restart could allow a second candidate to consume an already-exposed holdout. Needs confirmation that this class is never used in the actual `app.py` request path (only `SQLiteHoldoutPackageStore` should be).
- **LR-7 — Legacy `walk_forward()` (candle-count-based folds) remains reachable via `/api/research/robustness` and could produce non-calendar-aligned folds for gapped data**, distinct from the calendar-correct `walk_forward_evidence()` used by Ticket 16's typed endpoint. `gridlab/src/gridlab/research/walk_forward.py:281-295` (legacy `walk_forward`), consumed by `robustness_report` (`robustness.py:58`). This endpoint appears to be a pre-Ticket-16 legacy surface, not the Ticket 16 evidence path itself — worth confirming it is not presented to users as equivalent calendar-safe evidence.
- **LR-8 — `binance_high_frequency.py`'s millisecond/microsecond timestamp-unit detection is digit-count-based**, not range-based (`_timestamp`, ~lines 120-132: `width == 13` → ms, `width == 16` → us). This is safe for all realistic Binance timestamps (2017–2286 in ms) but is a brittle contract that would raise a misleading error rather than a clear diagnostic for any future out-of-range timestamp. Low priority; flagged for awareness only.
- **LR-9 — `test_ticket40_dataset_analysis.py`'s first two tests read a real, on-disk production archive path (`.studio/production-archive`) with no skip guard**, meaning they would fail with `StopIteration` on a fresh checkout/CI runner without a synchronized BTCEUR archive. This did not manifest in this audit's own test run (the archive was present, tests passed), but represents an environment-coupling risk for CI portability that should be verified on a clean machine/CI runner.

### Documentation and ticket inconsistencies

- Ticket 17 (`.scratch/grid-trading-mvp-implementation/issues/17-prove-panel-regime-adverse-robustness.md`) is marked `Status: resolved` with all nine acceptance-criteria boxes checked, and its "Answer" section states the evidence seam "covers... nine past-only analytical regime cells, five separate adaptation states... five adverse settings, combined event-capable stress" as if these were computed. Given D2's finding (the entire artifact is a hardcoded fixture), this ticket's resolution claim is materially overstated relative to the actual implementation. This is the single most important documentation/implementation gap found in this audit and should be corrected — either by implementing the real computation (preferred) or by amending the ticket to explicitly record that the current implementation is a placeholder fixture pending real computation.
- Ticket 16 does not mention the `initial_cash`/`COMMON_ALLOCATION_USDT` denominator mismatch (D1) anywhere in its Answer section, which states the metric is "calculated... on the common flow-adjusted allocation denominator" without qualifying that this silently breaks if a caller's `initial_cash` differs from 250. No corrective action was needed on the ticket text itself (the claim is aspirationally correct — it's the code that's wrong), but the gap between claim and code should be closed by fixing D1.
- Ticket 42's Answer section and the previously-updated `analysis/ui/experiments-workflow-analysis.html` state F1 ("Selecting a catalog symbol without a local dataset silently reverts to BTCEUR") is "Resolved — Ticket 42." Per CD-1, this is only true for the dropdown-select code path (`selectProductionSymbol`); the `refreshPanel` and `handoffSelectedDataset` code paths still contain the original defect. The ticket/analysis-artifact resolution claim for F1 should be considered incomplete until CD-1 is fixed, at which point the "Resolved" annotation would become fully accurate.
- All other ticket-status/acceptance-criteria reconciliation performed earlier in this session (Tickets 14, 16, 17, 18 unchecked-box cleanup) remains valid and is not contradicted by this audit — that prior pass corrected checkbox-only metadata omissions and did not re-verify the underlying implementation line-by-line; this audit is the first pass to do so and found the above gaps as a result.

### UX and research polish

- Consider surfacing, directly in the Studio UI, whether Ticket 17 evidence (once genuinely computed) is derived from a full backtest run vs. a cached/fixture value — an explicit "evidence freshness"/"computed vs. placeholder" indicator would make future regressions of this kind visible to an operator rather than silently trusted.
- The dual concurrent polling loops for a just-created research job (`startAdaptiveResearch`'s inline 50ms loop plus the mount-driven 250ms reconnect-poll `useEffect`, both active simultaneously per prior session's findings) are harmless today but represent avoidable API load and a maintenance hazard; consolidating to one polling mechanism (preferably the `activeResearchJobIds`-keyed `useEffect` pattern, which is the more robust of the two) would simplify the code and reduce backend request volume by roughly 5×.
- The experiments-job polling `useEffect` is keyed on the full `experimentsJob` object (`App.tsx:2022-2041`) rather than a stable derived ID string, unlike the research-job polling `useEffect` which correctly uses a derived `activeResearchJobIds` string. Aligning the two to the same dependency pattern would remove the "effect restarts every 250ms" churn and make the two polling mechanisms consistent and easier to reason about together.
- Consider adding an explicit UI indicator (e.g. a small "frozen — refresh to check archive again" note) whenever `selected` resolves to `undefined` for a pending symbol, distinct from the "still loading" state, so an operator is never left wondering whether the pending-symbol empty state is stale or current.

### Working correctly

The following important areas were independently checked (source-read, not just re-trusting ticket narratives) and confirmed correct:

- **Walk-forward fold calendar boundaries (Ticket 16):** `walk_forward.py:46-69` (`_fold_windows`) produces exactly 8 rolling folds of 24 training months + 3 test months using real calendar-month arithmetic (`_add_months`), fails closed on any missing calendar month, and reserves the following 12 months for the Ticket 20 holdout — this window is never exposed by `walk_forward_evidence`.
- **Expanding-sensitivity isolation from the primary rolling path (Ticket 16):** the rolling and expanding paths are computed as fully separate lists (`walk_forward.py:196-224`); the rolling path's parameters are selected only from the fixed training window, never influenced by the expanding history; the artifact records `"expanding_influences_primary": False`.
- **No future-data leakage in walk-forward slicing:** `_slice_months` (used at `walk_forward.py:200-215`) strictly bounds training data to `[training_start, training_end_exclusive)` and test data to `[test_start, test_end_exclusive)`, with `training_end_exclusive == test_start`, so training data never includes any candle at or after the test window's start.
- **Nine analytical regime cells stay structurally distinct from the five trading adaptation states (Ticket 17):** `panel_robustness.py:14-18` defines them as separate constant tuples (`REGIME_TRENDS × REGIME_VOLATILITIES` = 9; `ADAPTATION_STATES` = 5), and the artifact carries an explicit `analytical_cells_separate_from_adaptation_states: True` flag with no code path that conflates the two classifications. (This structural separation is real and correct even though the *values* within each cell are fabricated per D2.)
- **Buy-and-hold attribution is a visibly separate field from realized grid economics (Ticket 17):** `panel_robustness.py:119-121` places `buy_and_hold_base_appreciation` under a distinct `economics` key from `flow_adjusted_total_result` and `positive_realized_paired_cycle_evidence`; the frontend renders all three as separate labeled elements.
- **Holdout consumption correctly prevents runner-up substitution (Ticket 20):** `holdout_package.py:231-248` (`HoldoutConsumptionRegistry.consume`) and `SQLiteHoldoutPackageStore.expose` (lines ~497-519) both raise/reject if a different candidate attempts to consume an already-exposed holdout family.
- **`paper_start_authorized` defaults to and remains `False` throughout the holdout/candidate package flow (Ticket 20):** `holdout_package.py:327` and `admit_package` (line ~416) — no code path sets this `True`, and no `start_paper`-style method exists in this module. Confirms research workflows carry no accidental live/Paper trading authority.
- **Native 30-second archives are rejected at ingestion, and derived 30s diagnostics carry no promotion/fill authority (Ticket 19):** `binance_high_frequency.py:28-30` (`ArchiveEvidence.__post_init__` raises on native 30s), and derived diagnostics are explicitly flagged `native=False, promotion_eligible=False`.
- **One-second candle data carries no fill authority (Ticket 19):** `HighFrequencyManifest.candle_fill_authority` is hardcoded `False`.
- **Package artifact hashes are re-verified at holdout admission, rejecting tampered bundles (Ticket 20):** `holdout_package.py:406-418` (`admit_package`) recomputes observed hashes and compares against the package's declared `artifact_hashes`, raising on mismatch.
- **Frontend never recalculates backend-authoritative research metrics:** exhaustive read of the Evidence & audit / Candidate selection rendering code in `App.tsx` (~lines 749-905) found only pure display calls (`evidenceText(...)`) against backend-supplied JSON fields — no JS-side recomputation of DSR, drawdown, gate pass/fail, annualized return, or cycle counts. An explicit code comment at ~897-905 states this intent, and the code matches it.
- **Legacy blocking backtest endpoints are true compatibility wrappers, not a diverging implementation (Ticket 41):** `create_studio_backtest`, `create_manifested_studio_backtest`, and `create_production_archive_backtest` (`app.py:1261-1305`) all call the same `_resolve_experiments_request` / `_make_studio_backtest_run` functions used by the durable `_execute_experiments_job` path — confirmed by direct source read, not just the ticket's claim.
- **`resume_local_research_jobs()` resumes all three job families on backend restart (Ticket 15/41):** research jobs, experiments jobs, and archive-sync jobs are each re-queued for any `QUEUED`/`RUNNING`/`RESUMABLE` status found at startup, backed by passing tests `test_service_restart_resumes_unfinished_job` and `test_experiments_job_cancellation_and_resume_are_durable`.
- **`selectProductionSymbol`'s pending-symbol handling (the originally-fixed Ticket 42 F1 path) is correct:** `App.tsx:1938-1945` and its call site at `App.tsx:2092` correctly preserve the selected pending symbol, and the dependent "not downloaded locally yet" empty state with a symbol-specific "Synchronize" button renders correctly (`App.tsx:2599-2629`).
- **`StrategyFields`'s Symbol input is genuinely disabled/read-only in production mode, and remains a normal editable field in synthetic mode (Ticket 42 F2):** `App.tsx:474-476`.
- **Experiments job cache key is comprehensive and correctly invalidates on dataset resync (Ticket 41):** `experiments_jobs.py:37-52` builds the cache key from run kind, configuration, options, dataset identity (which itself includes partition identities and a candle-sequence hash), expected candle count, and requested range — any dataset resync that changes partitions changes the cache key.
- **The "Run production-history backtest" button's disabled logic correctly covers the three expected blocking cases** (job active, archive still loading, no verified range for the selected symbol): `App.tsx:2535-2539`.
- **Per-symbol readiness is correctly isolated from unrelated archive-wide blocking status (Ticket 40):** confirmed by `test_ticket40_dataset_analysis.py`'s `test_ready_symbol_stays_ready_when_archive_status_is_globally_blocked`, and independently by reading the underlying readiness computation.
- **All 54 backend pytest tests, 33 targeted gridlab research-area pytest tests, 26 frontend Vitest unit tests, and 10 Playwright browser specs (1 pre-existing skip) pass with no failures** as of this audit's commit.

### Prioritized action plan

| # | Action | Priority | Effort |
| --- | --- | --- | --- |
| 1 | Implement real per-symbol/per-regime/per-stress computation in `panel_robustness.py` to replace the hardcoded fixture (D2) | **P0** | Large |
| 2 | Fix the `flow_adjusted_return` denominator/numerator mismatch in `walk_forward.py:_fold_result` (D1); add a regression test with non-250 `initial_cash` | **P0** | Small |
| 3 | Pass `{ allowMissingSymbol: true }` in `refreshPanel` and `handoffSelectedDataset` (CD-1); add a regression test covering both paths | **P0** | Small |
| 4 | Clear `canonicalAdaptive` (or otherwise relabel as stale) when switching to a symbol with no resolvable dataset (CD-2); add a regression test | **P1** | Small |
| 5 | Derive `_reset_proof`'s fields from actual observed engine state rather than hardcoded assertions, or clearly relabel them as "by design" rather than "observed" (D3) | **P1** | Medium |
| 6 | Wrap the experiments-job dedup SELECT+INSERT in an atomic transaction (LR-1); add a concurrency regression test | **P1** | Medium |
| 7 | Change permanent poll-stop-on-error to retry/back-off in both research-job and experiments-job polling loops (LR-2) | **P1** | Small |
| 8 | Add an explicit "terminal-status" guard (not just `CANCELLED`) as the first check in `_execute_research_job`/`_execute_experiments_job` (LR-4) | **P2** | Small |
| 9 | Align the experiments-job polling `useEffect` to key on a stable derived ID string (matching the research-job pattern) instead of the full job object (UX/polish item, also reduces LR-3-adjacent churn) | **P2** | Small |
| 10 | Document (or implement) true cooperative cancellation for in-flight replay work (LR-3) | **P2** | Large |
| 11 | Confirm `HoldoutConsumptionRegistry` (in-memory) is never used outside test code (LR-6) | **P2** | Small |
| 12 | Add skip guards to the two environment-coupled `test_ticket40_dataset_analysis.py` tests that require a real on-disk archive (LR-9) | **P2** | Small |
| 13 | Clarify or remove the non-functional `seed` parameter's implied stochastic-behavior semantics in `candidate_selection.py` (LR-5) | **P3** | Small |
| 14 | Confirm legacy `walk_forward()`/`/api/research/robustness` is not presented as equivalent to the calendar-safe Ticket 16 evidence path (LR-7) | **P3** | Small |
| 15 | Replace digit-count timestamp-unit detection with range-based detection in `binance_high_frequency.py` (LR-8) | **P3** | Small |

### Final recommendation

**BLOCKED — FIX REQUIRED BEFORE USER VALIDATION**

This applies specifically to user validation of Ticket 16/17 research evidence and to the two reopened Experiments symbol-desync paths (CD-1/CD-2); it does not block starting Ticket 21, which is architecturally independent of these defects.

1. **What should the user manually test?**
   - Once D1 and D2 are fixed: manually run a walk-forward evidence request with the standard 250 USDT allocation and confirm the reported `flow_adjusted_return` values look sane relative to the underlying trade history; separately, run panel/regime evidence for at least two visibly different strategy configurations and confirm the nine regime-cell values and stress results actually differ between them (they should no longer be identical fixture output).
   - Once CD-1 is fixed: select an archive-pending symbol, click "Refresh local archive status," and confirm the selection is preserved (not silently reverted); repeat via the Data → Experiments "send to Experiments" handoff for a pending symbol.
   - Once CD-2 is fixed: select a ready symbol (Decision Insight card appears), then switch to a pending symbol, and confirm the card disappears or clearly relabels rather than continuing to show the previous symbol's grid.
   - Independent of fixes: manually exercise "Cancel" on a long-running Experiments job and confirm the operator's expectation (does cancellation actually free backend resources promptly, or only stop status updates?) matches the documented behavior once LR-3 is clarified.

2. **What should be fixed before Ticket 21?**
   - Nothing is a hard prerequisite for Ticket 21 specifically (Ticket 21 is a separate online-runtime layer with its own acceptance criteria, none of which depend on Ticket 16/17 evidence or Experiments UI state). However, D1, D2, and CD-1 should be fixed promptly regardless of Ticket 21 sequencing, since they affect trust in already-"resolved" tickets and reopen a bug the user has already reported once.

3. **What can safely wait?**
   - LR-1 through LR-9 and D3 are all lower-severity architectural/robustness concerns that do not currently produce incorrect user-facing results in normal operation; they can be scheduled as P1/P2/P3 follow-up work without blocking Ticket 21 or immediate user validation of the core research numbers (once D1/D2/CD-1/CD-2 are fixed).

4. **What is the recommended next ticket?**
   - Proceed with **Ticket 21** (mode-isolated adaptive runtime against a fake venue) as previously planned — it is architecturally independent of the defects found here. In parallel or immediately before/after, open a follow-up ticket (e.g. "Ticket 44 — Fix Ticket 16/17 research-evidence correctness and Experiments symbol-selection regressions") to track D1, D2, D3, CD-1, and CD-2, since these affect the integrity of already-"resolved" tickets and should not be silently left as audit-only findings.

---

# Resolution update — 2026-08-01 (Ticket 44)

The original findings above are preserved unchanged. This section records what has since been fixed.

**Repository:** branch `codex/ticket-44-research-evidence-and-symbol-desync-fixes`, based on `aadfb36`.

## Resolved

| ID | Severity | Status | Resolution |
| --- | --- | --- | --- |
| D1 | High | Fixed (Ticket 44) | `walk_forward_evidence` now fails closed when the spec's `initial_cash` differs from the declared 250 USDT common allocation (`walk_forward.py:195-200`), instead of dividing a real-`initial_cash` numerator by the fixed 250 denominator. Chosen over recomputing the ratio because the artifact and the Studio already published the 250 denominator as a fact; the contract was correct and merely unenforced. |
| CD-1 | High | Fixed (Ticket 44) | `refreshPanel` (`App.tsx:2119`) and `handoffSelectedDataset` (`App.tsx:2145`) now pass `allowMissingSymbol`, closing the two paths through which Ticket 42's fix could still revert an archive-pending symbol to BTCEUR. |
| CD-2 | Medium | Fixed (Ticket 44) | The characterization effect clears `canonicalAdaptive` before its early return (`App.tsx:2321`), so the Decision Insight card hides rather than showing a stale symbol's grid while claiming to reflect the current selection. |
| D2 | Critical | Deferred to Ticket 45 | Replacing `panel_robustness.py`'s hardcoded fixture with computed evidence is large, design-heavy work. Ticket 45 stages it (honest labelling first, then real breadth, past-only regime classification, real adverse re-runs, real concentration/attribution) under an explicit execution budget, and is blocked by Ticket 44 so the corrected denominator is not baked into every regime cell. |
| D3, LR-1..LR-9 | Low/medium | Open | Unchanged; see the original sections above. |

## New defect found while fixing D1

**D4 — Studio "Run Ticket 16 evidence" would have broken under the D1 fix.**
Severity: high (introduced-by-fix, caught before merge). The Evidence & audit button passed `configuration.default_spec` unmodified, and that preset carries `initial_cash: 10000`, so the new fail-closed check would have returned HTTP 400 for every click. This was invisible because `gridlab-studio/tests/test_ticket16_evidence_api.py` asserted only the OpenAPI schema and never executed the route — the same shape-only-coverage weakness that let D1 and D2 survive. Fixed by making the caller state the contract (`App.tsx` `runWalkForward` sends `initial_cash: 250`) and covering it from both sides with a route-level 400 test and a frontend request-body assertion.

This is worth recording as evidence for the audit's broader conclusion: **schema-shaped tests that never execute the path are the dominant coverage gap in this repository.** Every defect in this report (D1, D2, CD-1, CD-2, D4) sat behind a passing test suite.

## Verification after the fixes

- `python -m pytest gridlab/tests -q -k "walk_forward"` — passed
- `python -m pytest gridlab-studio/tests -q` — 55 passed (was 54; +1 new route test)
- `pnpm run typecheck` — passed
- `pnpm run test` — 29 passed (was 26; +3 new regression tests)
- `pnpm run build` — passed
- `pnpm run test:browser` — 10 passed, 1 pre-existing skip

## Revised recommendation

**READY AFTER POLISH** for the Experiments/symbol workflow and the Ticket 16 return contract: the symbol-desync paths and the walk-forward denominator are now correct and covered.

**Still BLOCKED for Ticket 17 robustness evidence** until Ticket 45 lands. Until then, no panel, regime, adverse-execution, or concentration number in the Ticket 17 artifact should be used to judge a candidate — it is identical for every input. Ticket 21 remains unblocked, as originally assessed.

## Ticket 45 follow-up — 2026-08-01

Ticket 45 implementation has begun. `panel_robustness.py` now executes declared
candle data through the canonical engine, invokes Ticket 16 walk-forward evaluation
per eligible panel symbol, classifies regimes from past-only observations, replays
each named execution stress with changed engine assumptions, and preserves separate
buy-and-hold and paired-cycle attribution. Dataset identities and execution budgets
are emitted. Missing/insufficient coverage is explicitly `INCOMPLETE`, and Ticket 18
candidate selection refuses absent, fixture, or incomplete Ticket 17 provenance.

This is not a resolution of D2 yet: durable job execution, verified production-range
admission, complete regime-cell coverage, and full repository verification remain
outstanding. Ticket 17 remains blocked for candidate/promotion decisions.

## D2 resolution — 2026-08-02 (append-only)

**D2 (Critical, "Ticket 17 evidence is a hardcoded fixture") is resolved at the
computation layer.** `gridlab/src/gridlab/research/panel_robustness.py` no longer
contains a single literal economic result. Every reported number derives from one of
three named paths: direct engine output (`run_backtest`, `walk_forward_evidence`),
attribution over the real trade ledger (`pnl` bucketed by actual `closed_at`), or
past-only classification via the new `regime_classifiers` module.

The previous follow-up note (2026-08-01) described an implementation that did not
hold up under inspection, and is superseded rather than deleted. Specifically, that
implementation: compared artifacts including their own configuration-hash echoes, so
its "different configurations produce different evidence" test could not fail;
left three of five adverse settings as silent no-ops producing byte-identical
results; retained hardcoded `adaptation` and `invariants` blocks; reported
`max_interval_share` as literally the same expression as `max_symbol_share`; and
declared `mode: "bounded_synchronous"` for a 96-second operation. Those defects are
corrected here.

Root causes of the no-op stresses, recorded because they are easy to reintroduce:
`SlippageConfig` applies to market and triggered-stop fills only, so slippage is
inert for a grid of resting limit orders; `FillConfig.mode` already defaulted to
`CONSERVATIVE`; and `FillConfig.participation` is a fraction of *bar volume*, so a
constant cap never binds unless derived from order size. Each of the five settings
now records `changed_execution_configuration`, `changed_replay_inputs` and
`changed_result`, and a test asserts all five move the outcome distinctly.

**Verification.** 433 gridlab, 57 backend, 32 frontend unit and 10 browser tests
pass, alongside frontend typecheck and production build.

**What remains (Stage 6).** Ticket 17 stays unresolved. The Studio still cannot
produce a *fully* computed artifact, because `panel_data` must be supplied by the
caller and the Studio sends one symbol. The route therefore returns
`computed: false` with `panel.symbol_results` unverified, and candidate selection
refuses eligibility — the fail-closed behaviour is correct, but it means panel
breadth is not yet demonstrable in the product. Closing this requires backend-owned
resolution of the frozen ten-symbol EUR production panel into declared candles,
which needs a declared resampling contract (production partitions are 1-minute bars,
~2.6 M per symbol over 60 months) and the durable Ticket 15/41 job machinery. The
computation seam already accepts `progress`/`should_cancel` and raises
`EvidenceCancelled`.

**Recommendation unchanged for Ticket 21:** unblocked. Ticket 17 robustness numbers
are now real but incomplete, and the artifact says so itself rather than implying
otherwise.

## Ticket 46 implementation note — 2026-08-02 (append-only)

Ticket 46's Stage 6 code has landed. The repository now contains:

- a backend-owned Ticket 17 durable-job family on `SqliteStudioRunStore`;
- backend resolution of the canonical five-symbol EUR research panel from the
  synchronized production archive, plus the proposed symbol when distinct;
- a declared deterministic `1m -> 1d` resampling contract with its own series
  identities, explicit dropped-final-partial-bucket behaviour, and explicit gap
  metadata that now feeds `regimes.coverage_complete`;
- fail-closed recorded reasons when a symbol does not cover the required
  60-month window;
- Studio polling/cancel/reattach for the new durable Ticket 17 job.

**Five vs ten decision, measured rather than guessed.** On 2026-08-02 I queried live
Binance archive coverage for all ten `FROZEN_EUR_SYMBOLS` via
`OfficialBinanceCatalogClient.archive_coverage()`:

- `BTCEUR`, `ETHEUR`, `SOLEUR`, `XRPEUR`, `ADAEUR`, `BNBEUR`, `DOGEEUR`,
  `XLMEUR`, and `LTCEUR` all cover the required 60-month window ending
  2026-07-31;
- `PEPEEUR` does not (first date `2024-05-23`).

So the earlier suspicion that the thinner tail would collapse the effective panel back
to five was only partly correct: it would collapse only one of the extra five. I still
kept Ticket 17 breadth on the canonical five-symbol `PANEL_SYMBOLS`, plus the proposed
symbol when distinct, because Ticket 17's acceptance criteria name that research panel
specifically and ten would roughly double an already-durable daily run (~139 s for the
five-symbol panel) for no acceptance-criteria gain.

**Current state.** This closes the architectural/product gap: the Studio can now start
and poll a backend-owned Ticket 17 job instead of relying on caller-supplied
`panel_data`, and the shipped route is fully real — it uses
`StudioProductionPanelRepository`, production snapshot manifests, snapshot candle
loading, the declared resampling contract, and the real Ticket 17 producer. The test
suite now also includes an exact real-path route proof through those same functions
using a realistically fixtured archive and reduced test-only calendar constants so CI
runtime stays bounded. Ticket 46 is therefore resolved; remaining Ticket 17 questions
are research outcomes, not plumbing or provenance defects.

## Ticket 46 finalization pass — 2026-08-02 (append-only)

A finalization/handoff pass was done on branch `ticket-46-panel-dataset-backend`
(commit `51da592`, still unmerged into `main`, which remains at `00ad306`) to remove
ambiguity from the note above before this ticket is treated as closed. Nothing in the
implementation changed; only the documentation and its precision.

**Independently re-verified in this pass:** `git status --short` shows only the
pre-existing untracked `agentic_outputs/` (untouched); branch is
`ticket-46-panel-dataset-backend`; `git var GIT_AUTHOR_IDENT` and
`GIT_COMMITTER_IDENT` both report `Sersultanov, Usam <usam.sersultanov@gmail.com>`;
`AGENTS.md` was not touched by the Ticket 46 commit. Re-ran
`gridlab-studio/tests/test_ticket46_panel_robustness_jobs.py` and
`gridlab/tests/test_ticket17_panel_robustness.py` directly (not trusting the prior
subagent's report alone): **41 passed in 279.34 s**.

**The one place the note above was imprecise, corrected here:** "the shipped route is
fully real" is true of the *code path* (no shortcut/mock in production code), but the
test suite that proves it operates at **reduced scale**, not full declared scale.
Three distinct levels exist and must not be conflated:

1. Fast fixture-substituted route tests (`build_panel_robustness_base` fully
   replaced) — prove job lifecycle, HTTP polling, cancellation, and restart-resume
   only; they do not touch panel resolution, the snapshot loader, or resampling.
2. One real-path route test
   (`test_ticket46_real_production_loader_path_yields_computed_true`) — runs the
   genuine, unmodified chain (`StudioProductionPanelRepository` →
   `create_production_snapshot_manifest()` → `load_production_snapshot_candles()` →
   `resample_panel_minutes()` → `panel_regime_adverse_evidence()`), but with
   `REQUIRED_MONTHS` monkeypatched to `14` (not the declared production `60`),
   `TRAIN_MONTHS=1`, `TEST_MONTHS=1`, `ROLLING_FOLDS=1`, and a short fixtured archive
   window. This is real proof the wiring is correct; it is not a full-scale run.
3. **No test anywhere in this repository has executed the full declared 60-month,
   ~2.6M-bar-per-symbol production computation through this path, and its real
   wall-clock cost through the new durable-job wiring has not been measured.**
   Ticket 45's ~139 s figure was measured for the evidence producer alone, fed daily
   bars directly, before this ticket's loader/resampling path existed — it is not a
   measurement of the new end-to-end path at declared scale. Also, **no
   browser/live-Studio verification has been performed for this feature**;
   `pnpm run test:browser` requires a live backend on `127.0.0.1:8000`, which was not
   available in this sandboxed environment, and was not run.

**Restated status, precisely:**

- **Ticket 46** — the backend-owned panel resolution, resampling contract with its
  own deterministic identity and gap propagation, fail-closed coverage handling, and
  durable job (progress/cancel/resume/reattach) plus Studio polling are implemented
  and proven correct at the reduced scale described above. On that basis Ticket 46's
  acceptance criteria, as written, are satisfied. Full 60-month timing and
  browser/live-backend verification are open follow-ups, not defects in the
  plumbing, and are called out so they are not mistaken for having been done.
- **Ticket 17 remains unresolved**, as it was before this pass, and this pass makes
  no change to that. Its nine acceptance criteria are checks against a specific
  candidate's evidence; no candidate's full-scale evidence has been produced through
  this path and checked against those gates. `provenance.computed = true` reachability
  is a plumbing/provenance property, not a candidate passing Ticket 17's robustness
  gates — the two must not be conflated, and this ticket file and Ticket 17's file
  have been edited in this pass to make that distinction explicit rather than implicit.
- The branch has not been merged into `main` and this pass does not authorize that;
  merging remains a separate, explicit decision.

## Ticket 46 real full-scale archive and browser verification — 2026-08-02 (append-only)

Follow-up verification was performed on branch `ticket-46-fullscale-verification`
after `main` had advanced to `bee2c99` ("Merge Ticket 46: backend-owned panel
robustness jobs"). This pass did four things:

1. re-read `AGENTS.md`, Tickets 17/45/46, and the finalization section above before
   touching code;
2. executed the **real** `/api/studio/panel-robustness/jobs` route against the
   already-synchronized on-disk production archive at the declared Ticket 17 calendar
   constants (`REQUIRED_MONTHS = 60`, not reduced);
3. ran the real browser suite (`pnpm run test:browser`) with Playwright starting a
   live backend;
4. re-evaluated Ticket 17's nine acceptance criteria against the actual resulting
   artifact rather than against reduced-scale CI fixtures.

### Real full-scale route result

The run used `BTCEUR` and the archive's latest local verified range
`2023-04-01T00:00:00Z .. 2026-07-29T00:00:00Z`. Ticket 46's backend-owned resolver
correctly derived the required Ticket 17 evidence window
`2021-07-01T00:00:00Z .. 2026-07-01T00:00:00Z` and the declared
`1m -> 1d` contract (`open:first, high:max, low:min, close:last, volume:sum`,
gaps preserved, trailing partial final bucket dropped).

**What the archive actually contains:** no canonical panel symbol has one contiguous
verified local range covering that full 60-month window. The longest contiguous
verified spans currently available are about `1214-1215` days beginning
`2023-04-01`; `PEPEEUR` is shorter still at `795` days. The run therefore never
reaches a real walk-forward replay:

- `walk_forward_runs = 0`
- `provenance.computed = false`
- `unverified_sections = ["adaptation", "concentration", "economics", "gates",
  "invariants", "panel.symbol_results", "regimes.cells", "stress"]`
- `panel.breadth_rule = { symbols_passing: 0, required_symbols: 4, proposed_symbol_passing: false, passed: false }`
- `regimes.observed_cells = 0`, `regimes.total_cells = 9`, `regimes.coverage_complete = false`

Measured times from `analysis-reports/artifacts/ticket46-fullscale-verification.json`:

- client-observed wall clock including polling: **0.735 s**
- job `created_at -> completed_at`: **0.408 s**
- job `started_at -> completed_at`: **0.369 s**
- artifact internal measured compute time: **0.157 s**

This does **not** supersede the earlier `~139 s` Ticket 45 figure; it explains why
that figure is not observed here. The earlier number described the heavy evidence
producer once daily bars already existed. This new real-route run fails closed before
any of those engine replays can legitimately start because the archive lacks the
declared contiguous verified window.

### Real bug found and fixed in this pass

The first declared-scale run exposed an honest route bug: when the proposed symbol
itself lacked the required 60-month coverage, the durable job was ending in
`RESUMABLE` with `ValueError: Ticket 17 requires declared candles for the proposed
symbol BTCEUR` instead of sealing an incomplete artifact that recorded the real
coverage reason. That violated Ticket 46's intended fail-closed behaviour.

The bug was fixed in this pass by making the evidence producer return an incomplete
artifact when the proposed symbol is present in `panel_data` but deliberately empty
for a recorded production-coverage reason, while preserving the old direct-API
exception for truly undeclared caller input. Regression coverage was added in both:

- `gridlab/tests/test_ticket17_panel_robustness.py`
- `gridlab-studio/tests/test_ticket46_panel_robustness_jobs.py`

Re-ran the full focused suites after the fix:

- `gridlab/tests/test_ticket17_panel_robustness.py`
- `gridlab-studio/tests/test_ticket46_panel_robustness_jobs.py`

Result: **43 passed**.

### Real browser verification

Playwright was then run from `gridlab-studio/frontend-typed` with the vendored
toolchain. The configured `webServer` command
`python ../../tools/run_studio_for_browser.py --port 8013` successfully started a
live backend, and the suite result was:

- **10 passed**
- **1 skipped**
- **35.9 s**

I also attempted the user-requested manual backend start on `127.0.0.1:8000`.
That explicit launch failed with `WinError 10048` because a local backend was already
bound to port `8000`; `GET http://127.0.0.1:8000/api/health` nevertheless returned
`{"status":"ok","service":"gridlab-studio","version":"1.0.0"}`, so a real backend
was already live there.

### Ticket 17 re-evaluated against the real artifact

The nine acceptance criteria are no longer "not yet evaluated"; they are now
evaluated and mostly **not met** because the archive does not provide the required
contiguous verified panel window:

1. breadth across at least four of five including the proposed symbol — **not met**
   (`symbols_passing = 0`);
2. nine regime cells with required calendar coverage — **not met**
   (`observed_cells = 0 / 9`, `coverage_complete = false`);
3. analytical regime cells remain distinct from adaptation states — **structurally
   preserved**, but not enough to resolve the ticket because `adaptation` is
   unverified in this run;
4. all five adaptation states and no-chase/freeze behaviour proven — **not met**;
5. positive-cell breadth / sideways positivity / adverse-risk / non-dominance —
   **not met**;
6. flow-adjusted total versus realized paired-cycle gate remain separate —
   **structurally preserved**, but the economics section is unverified here;
7. five adverse settings applied on every applicable scope — **not met**;
8. combined event-capable stress positive, no terminal stop, invariants preserved —
   **not met**;
9. buy-and-hold attribution visible beside realized grid edge — **structurally
   preserved**, but not computed in this incomplete artifact.

So the decisive conclusion changes in one important way: **Ticket 17 is now blocked
by a real archive/data-readiness finding, not by the Ticket 46 plumbing gap.**
Ticket 46's route and Studio seam are real and verified; what they now honestly say
is that the current local production archive does not yet contain a contiguous
verified 60-month window for the canonical five-symbol panel.

## Ticket 59 current-policy candidate evidence — 2026-12-02

This append records the subsequent Ticket 59 continuation. It preserves the
Ticket 46 result above as a historical finding for its earlier archive snapshot
and fixed calendar. The operator authorized calendar selection from verified
archive availability. The existing production archive was reused in place; no
archive data was downloaded or duplicated, and the calendar was not selected
from economic performance.

### Archive-derived calendar and preflight

All five canonical panel symbols have complete verified source availability
over `[2021-07-01, 2026-07-01)`. The Ticket 59 resolver derived this 60-month
source window from the local analysis-coverage metadata and the declared
48-month development plus 12-month locked-holdout geometry. It places the exact
bounded Search window `[2025-06-01, 2025-07-01)` inside development:

- Development: `[2021-07-01, 2025-07-01)` — 48 months.
- Rolling-primary: eight consecutive three-month test folds after 24-month
  training windows; expanding-window sensitivity remains separate.
- Locked promotion holdout metadata: `[2025-07-01, 2026-07-01)`, status
  `NOT_EVALUATED`, values not exposed. The producer receives only the
  development snapshot; no holdout dataset identity or values are returned.
- Required panel breadth remains four of five and all existing economic, risk,
  execution, accounting, and correctness gates remain unchanged.

The earlier fixed `[2020-07-01, 2024-07-01)` candidate attempt had only three
complete canonical members. Its previous producer path spent about 7.9 minutes
and reached about 6.43 GiB before sealing incomplete evidence because the
coverage rejection happened after expensive snapshot/replay work. The current
backend readiness boundary resolves the candidate calendar from archive
metadata before production snapshot loading, reports per-symbol range failures,
and refuses admission when no Search-in-development calendar has both the
proposed symbol and at least four canonical members. Focused tests assert that a
blocked candidate is stopped before the production loader. The current
eligible calendar passed preflight and proceeded through the actual producer.

Ticket 79's three-sample raw workstation measurements and Ticket 92's
production qualification report were regenerated through their existing
scripts. Raw report identity
`sha256:7041084d99f163bd6989c91f2562bf71daa04f69792210c43a3270c0148fb167`
matches current workstation identity
`sha256:9139b69176fd9203bf2e25aa3f2ca1c328694740621dbf105a988fe3c65724aa`,
source revision `86d9191c897954c2dcb2d5574ed95df44752c973`, capacity-scope
identity `sha256:00416b18b712448be4f3dfbac90854d0384db92b194d8eeb35ddd5d7e6ddac9b`,
and dependency identity
`sha256:6de9f27afd4830b1cc03ce9a3072db00b5b17df1e86fccd88c5e6f57fff534b5`.
Ticket 92's “predecessor” label identifies that raw Ticket 79 report's role as
the input to the later qualification; it is not a prior-workstation measurement.
Ticket 79 uses a deterministic synthetic capacity fixture, while Ticket 59's
candidate evidence below is from the checksum-verified production archive.
Current Ticket 92 status is **BOUNDED**: the 512-trial/90-day raw family measured
627.676271 seconds against a 900-second limit; the bounded 32-trial production
probe measured 4.519902 seconds, and restart/cache reuse executed zero and
reused all 32 immutable artifact bindings. Heartbeat latency measured
731.331 ms against the 50 ms target and remains explicitly missed. Full
10,000-trial canonical replay remains **UNQUALIFIED**. The admitted Search below
used only two trials; no admission bound or Search gate was bypassed.

### Real candidate-bound production workflow

The fresh isolated real-backend browser run created and reopened a Research
project, bound the verified BTCEUR strict range, saved the immutable
configuration, completed the buy-and-hold benchmark, ran a production-admitted
two-trial Search, bound both exact candidates, and submitted two durable Ticket
17 jobs. Both jobs completed under
`gridlab/ticket-59/development-only-panel-robustness-job/v4` and returned
`computed=true`, all eight required sections, and no unverified sections.
Each artifact contains five verified canonical symbols and actual rolling and
expanding evidence. The 12-month promotion holdout remained
`NOT_EVALUATED`/unexposed.

| Candidate | Search result | Search configuration | Ticket 17 job | Artifact | Candidate configuration | Panel execution |
| --- | --- | --- | --- | --- | --- | --- |
| 0 (`grid.levels=8`) | `research-result:sha256:e34f5edc23ba32a41e84ec58675d75b735ee23a5a33a8764ee217ff28082fbd4` | `research-config/v1:sha256:e46e13a77f86b29a1ccf2a4d43865a0b0c1f8dc1bb0f72993df9f3c2c4217b13` | `cadb1db4-fc69-46c7-ae02-2cf42e01f4b9` | `sha256:sha256:05d6c8cb5d3500241dec597dccb2359dbf630e0dc3be78594149de6b7290e377` | same as Search configuration | `sha256:d27cd0c0a24c9cbffcf0388cb9f8dd5ee6af07104e92f69da727a0b13078c98c` |
| 1 (`grid.levels=10`) | `research-result:sha256:ca96e91995bf7bed3be639da8c59e4224e26e3ed651f71d883191246f3e3172c` | `research-config/v1:sha256:197721c245b210846641315b96e6ffe74f0543ed163ce9ec2786cbd675d087c4` | `92167c39-390d-4054-aa5b-a3f6a72cf2be` | `sha256:sha256:799ff5366039d5f1d7751eee816b21c2e6b1317122316b96eb6ba2e3a2a30449` | same as Search configuration | `sha256:deb3b93e929ea6ab6b067f37130389e3702576bacad16c8564a8b25a5499a435` |

Project `cca4ff78-b592-4289-b960-008c04763151`, Search job
`58f436ea-03e0-4054-8009-a2d836141e1f`, and calendar identity
`sha256:dbabe81a68c71bfe851a29c70fd91ba3d00a33b893519880faa3bf65729144fe`
bind both candidates to the same data-selection identity
`2dd4db84c82efc4c8ad51c918e9e98ad1a0e10190f5b675071ea057e93c30b2e` and
strict range identity
`998547e5b713743866b9d33f6e15f621fbf4c35e11669384327d32bb5c6c07f2`.
The five development dataset identities were BTCEUR
`sha256:19a243a864b48c53bd1abee8b18cfb14fe329ca9f71c0ddc13904ed1b8b8ebe4`,
ETHEUR `sha256:ee628a7783e6026172553b8b5a617a35f8142a27466bbf63f65a53eb332b2cc1`,
SOLEUR `sha256:e11a305176484baf63e5a63661523902a0df77d9b533dced6fbd6e6ea21965b0`,
XRPEUR `sha256:2463e89ebd351cd0fa5ea60e5c3810d566fe4927ea5dde4ce6aacc9e36298e7f`,
and ADAEUR
`sha256:55633d25fd5fa15920f866cf3b8d5fac552775945c1265b70539d4df875e2747`.

The backend gate result for both candidates was `FAILED`, an honest computed
negative result. Both had zero passing symbols against the required four;
positive-regime-cell and sideways-aggregate gates failed, and regime coverage
was 8/9 observed cells. Calendar coverage was complete, adverse-cell risk and
event-capable stress invariants were evaluated, and no browser override or gate
compensation exists. The actual combined stress flow result was `0` for
candidate 0 and `0.013602384090943609` for candidate 1 (candidate 1 combined
stress drawdown `-0.005616213213290113`). This demonstrates materially different
computed evidence through the exact candidate-bound producer path without
claiming either candidate is economically eligible.

The browser reloaded after candidate 0 submission and reattached to the same
durable job and project/Search/result identity. It retrieved both computed
artifacts, submitted an exact-identity reuse for candidate 0 (cache job
`961d1771-743a-4ef8-b474-6ff5c1578e5c`, same artifact identity), showed the gate
matrix, loaded Performance, Regimes & adaptation, Robustness, Evidence & audit,
and Compare, and clicked summary cells through to exact upstream artifact
records. The real Search summaries were excluded from comparison because their
`paired_cycles` provenance was unverified; the UI showed those exclusions rather
than silently aligning or ranking them.

### Measurements, verification, and limits

Measured on this workstation during the fresh real workflow:

- Durable producer time: 752 seconds and 666 seconds; browser-observed submit
  to completion: 755.803 seconds and 669.498 seconds.
- Backend process peak working set sampled every 500 ms: `6,920,276,920` bytes
  (6,600 MiB).
- Candidate evidence JSON response bodies: `1,176,020` and `1,176,173` bytes;
  artifact materialization took 92 ms and 114 ms.
- The loaded regimes partition was `37,099,611` bytes with a 1,125 ms response.
- Isolated SQLite footprint grew from `307,200` to `16,453,632` bytes over the
  full workflow (`+16,146,432` bytes), including project/Search, durable jobs,
  artifacts, and indexes.

Focused candidate-evidence backend tests pass **38/38** on the final selector.
The new noncanonical-proposal tests prove that an external proposed symbol cannot count
toward canonical four-of-five breadth, and that an eligible four-symbol
calendar containing the proposal is selected over a broader canonical-only
calendar. Ticket 17 producer, Ticket 46 route/artifact, Ticket 92 qualification,
and V2 Results/client/routing/typecheck verification completed. The focused
Ticket 17 producer suite passed, Ticket 88 artifact plus Ticket 92 capacity
tests passed 26/26, and the final V2 Results/client/routing tests passed 43/43
with TypeScript typecheck. Five Ticket 46 producer/route/boundary tests passed;
its live-month cancellation route still fails on the absent official
`BTCEUR 1m 2026-11` checksum, reproduced on the integration base. The fresh
real-backend Playwright scenario passed **1/1** in 25.1 minutes. A second
final-source reconnect passed **1/1** in 41.2 seconds using the persisted exact
artifacts, confirming current identity and freshness without recomputation.
Independent Standards review confirmed both calendar-readiness P2 findings
resolved; Spec review passed the end-to-end implementation and exact candidate
evidence.

The research-integrity verifier stops at the static quality-baseline stage,
before its pytest phase; the same baseline failures were reproduced against the
integration base. The Ticket 59 comparison-loop mypy finding was fixed. Remaining
baseline failures are the two Ticket 46 cases, Ticket 57 persisted-payload
identity, four V2 Data/configuration browser cases, one Classic GridLabPanel
case, and Ticket 83 dirty-tree sensitivity. Existing Starlette/httpx, FastAPI
lifespan, Pydantic field-shadow, NumPy timezone, and browser color-environment
warnings remain.

**Ticket 59 acceptance: PASS.** Implementation commit
`4ec7db50cbfd10c21aede3a059433fe7c6d4c3ac` was merged into
`codex/regime-aware-research-studio-migration` at
`d5579ee8055b72ae05519ff1f11b59563d018315`. This result does not establish promotion
eligibility or profitability. No holdout data was evaluated or exposed; no
Ticket 60, Ticket 107, or online-runtime work was started; no trading authority
was granted. Ticket 60 remains blocked by Ticket 58.
