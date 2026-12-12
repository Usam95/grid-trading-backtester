# GridLab Research Studio V2 · test6 execution review

12 December 2026 · Ticket 58 follow-up · BTCEUR Spot · Development evidence only

## Executive summary

One closed trade and zero paired cycles are reproducible. The chart hid a real bootstrap acquisition and a seeded sale. The strategy built twelve prices but funded just one permitted seed order. After the grid was cancelled for a transition, no subsequent candidate that reached funding validation passed. Final equity, fees, realized P&L and reported drawdown reconcile. This is insufficient activity to infer strategy quality.

[Open the isolated diagnostic reproduction](http://127.0.0.1:8058/research-v2/#/projects/769a7e6b-5445-4522-b5c1-49f5f86da04b/results/search/local-replay-27fb1aacc8b0069d/trials/0?result=research-result%3Asha256%3Aa17079757b6d33fb688e0dc989be7c7d9bd2049bd97950d38b65af8c6bb6ea8b&section=grid_and_trades) · [Open the saved trial in the isolated copy](http://127.0.0.1:8058/research-v2/#/projects/769a7e6b-5445-4522-b5c1-49f5f86da04b/results/search/f099444e-6f2f-4da1-af13-865b4cbb71d9/trials/0?result=research-result%3Asha256%3A0475dd8025f2d1e867f7fca1c255504246748a74215b261cb9577ab2238e997c&section=grid_and_trades)

Choose **First trade** for the opening purchase, **Next** for the sale and **Zoom to grid** for 400 exact candles. Expand the epoch below the plot to read normalized level prices. No paired-cycle connector should appear.

## Source and controls

- Original project test6, 769a7e6b-5445-4522-b5c1-49f5f86da04b. Job f099444e-6f2f-4da1-af13-865b4cbb71d9, ordinal 0.
- Result research-result:sha256:0475dd8025f2d1e867f7fca1c255504246748a74215b261cb9577ab2238e997c. Artifact research-artifact:a15c7b44fa62dabc92a49b834d6cd952c8636a2f4902154228f60da051acca24.
- Viewed the original SQLite database read-only. Copied the selected project, related selection/configuration rows, job, artifact and its shared chunks into a separate local review database. No original project writes, reserved interval queries, venue access, Search campaign or capacity changes.
- The one controlled replay used the saved strict, ready selection and effective settings. Checked dataset and range identity, SHA-256 for compressed and decoded bytes of all 514 market chunks, indices and minute-by-minute UTC continuity. No archive re-download. Exact range [2025-02-01 00:00, 2026-02-01 00:00), 525,600 candles.
- Dataset d26ee072d9940eed1cc114f3b8377e036117771589a6df0f42eb124eda389272. Range 60dfc9ddb9f90fb5f1bf4a02212aa8151fe514fb7df7931351e1ba5cab83b766.
- Diagnostic job local-replay-27fb1aacc8b0069d. Result research-result:sha256:a17079757b6d33fb688e0dc989be7c7d9bd2049bd97950d38b65af8c6bb6ea8b. Imported the actual replay through SqliteStudioRunStore with a distinct local content-based identity, no ranking or portable build qualification. The review envelope is an offline import, not a worker admission receipt. The source job had a dirty build at 5393e50. The replay ran during development before the final retry optimization, epoch reason correction and admission counters. Its counters below came from instrumentation. No second annual execution was run.

## Chronology and economic interpretation

| UTC | Bar | Observation |
|---|---:|---|
| Feb 1 00:00 | 0 | €250 grid allocation. LONG bootstrap targets €125. Open 99,015.03, impact 0.02%, executed 0.0012 BTC at 99,034.833006. Quote holdings after fee €131.0393585931928. |
| Feb 1 onward | 0–2627 | 41 classifier warm-up bars. The 100-bar rolling range and admission checks are separate. No accepted grid order before 2628. |
| Feb 2 19:48 | 2628 | Close 96,062.99. Raw regime UNCERTAIN. Twelve normalized levels, eleven below the close. BUY permission denied. One seeded SELL at index 11 for 0.0008 BTC. |
| Feb 2 19:49 | 2629 | Next candle high 96,103.46 crossed 96,079.78. SELL filled at its limit. Blocked exposure branch returned before normal replenishment. No paired BUY lot or paired rung sell obligation existed. |
| Feb 2 19:49–20:15 and Feb 3 01:26–02:27 | 2629–2655, 2966–3027 | 89 bars in explicitly recorded blocked exposure intervals. These do not cover the rest of the year. |
| Feb 3 02:28 | 3028 | Requested transition cleared the outgoing plan and issued cancel-all. No resting order remained to cancel. |
| Feb 3 02:29 | 3029 | Reconciliation rejected the replacement. Six BUYs required €435.13936482016 including maker fees against €207.82631876919. Six SELLs would also require 0.0048 BTC against 0.0004. Quote was checked first. |
| Through Jan 31 2026 23:59 | 525599 | No further accepted plan. Retained 0.0004 BTC at 66,583.08. No terminal disposal. |

Normalized grid prices in EUR from the replay, in index order

    93961.75    94154.2981  94346.8463  94539.3945
    94731.9427  94924.4909  95117.039   95309.5872
    95502.1354  95694.6836  95887.2318  96079.78

The regime policy's allow method filters BUYs in UNCERTAIN and TREND_DOWN. It lets inventory-reducing SELLs through. The configurable transition action list and this side filter operate at different boundaries. The hold-only UNCERTAIN transition policy should not be read as a guarantee of no seeded SELL. This distinction warrants an explicit product decision. No policy was changed to increase activity.

After bar 3028, 12,998 candidate validations failed, including the first replacement. Base holdings were first binding 9,056 times and quote holdings 3,942 times. These are counts of attempts, not percentages of inactive bars. Some candidates can fail both constraints. No-action bars and earlier filters do not enter these totals. There were 52,796 later closes within the old boundaries, which were no longer active. Full raw classifier totals from 1,027 stored indicator chunks were 279,806 UNCERTAIN, 245,775 RANGE_NORMAL, 11 TREND_UP and 8 TREND_DOWN. Warm-up overlaps these states. The very low trend frequency deserves a separate classifier review.

## Hypothesis assessment

| Hypothesis | Finding | Basis |
|---|---|---|
| Insufficient capital, excessive density, quote or base shortage | Configuration limitation | €80 fixed quote per level, nominal full-target €960. The one-order subset was affordable. The replacement failed whole-plan funding. |
| Minimum notional, tick, step, zero rounding | Refuted for the observed executions | Declared minimum €5, minimum and step 0.0001 BTC, tick €0.0001. At the top, €80 rounds down to 0.0008 BTC, €76.863824. |
| Incorrect bootstrap or grid activation | Refuted for this replay | Opening holdings reconcile and all twelve prices were materialized. Bootstrap precedes indicator readiness. |
| Replenishment, exposure restrictions, re-entry | Intended restriction with a design limitation | Blocked posture skips the normal fill reaction. No deferred re-buy was recorded after the block. The strategy retries after failed replacement and can recover with funding in a synthetic test. |
| Permanent safety or regime deadlock, permanent price escape | Refuted as sole cause | Repeated validation attempts and later returns to the range. |
| Excessive adaptation thresholds or cooldown | Insufficient evidence for a defect | 120-bar minimum age and cooldown, five-bar persistence. A real request occurred. No parameter tuning. |
| Intrabar matching, trade count | Correct under the declared simulation with methodological limits | Next-bar crossing, no same-bar seed execution. FIFO closing trade differs from a completed paired cycle. Intrabar order is ambiguous. |
| Compiled divergence, incorrect mapping | No discrepancy observed in bounded comparisons | Same effective configuration and execution identity. Full separate cross-mode history remains unverified. |
| Missing evidence | Confirmed defects | Bootstrap event omission, managed-only grouping, empty coverage, missing plan trace, overwritten epoch reason. |

## Financial reconciliation

| Metric | Saved | Reproduction |
|---|---:|---:|
| Initial allocation | €250 | €250 |
| Final equity | €234.459550769193 | €234.459550769193 |
| Net P&L | −€15.540449230807 | −€15.540449230807 |
| Total return | −6.21617969% | −6.21617969% |
| Maximum drawdown magnitude | 6.91830528% | 6.91830528% |
| Fees | €0.1957056236072 | €0.1957056236072 |
| Realized trading P&L | −€2.5201340952048 | −€2.5201340952048 |
| Closed trades / paired cycles | 1 / 0 | 1 / 0 |
| Remaining BTC | 0.0004 | 0.0004 |
| Average utilization | 14.6568% | 14.6568% |
| Visible fills / planned prices | unavailable / absent | 2 / 12 |

Independent decimal check from executed price and quantity gives purchase principal €118.8417996072 and sale proceeds before fees €76.863824. At 0.1% each, fees sum to €0.1957056236072. Subtract the purchase and both fees from €250, add the sale, then add €26.633232 marked base holdings. This reproduces equity within the original floating representation. Selling two thirds of the bootstrap lot realizes −€2.5201340952048 after proportional costs. The remaining marked difference is −€13.0203151356024. Realized trading P&L here is not paired-cycle profit.

The independent high/low equity envelope reached €250.7757507691928 and later fell to €233.4263187691928 at the €64,000 low on bar 525284. This confirms the reported drawdown for this trace without establishing within-candle sequencing. Fee-free close-to-close hold returned approximately −32.7059%, a difference of +26.4897 percentage points. The comparison uses the engine's fee-free baseline. It is distinct from a separately admitted benchmark.

Spacing is roughly €192.548 per step. The stored thin-margin warning compares 0.2026% with 0.2000% two-maker fees, before rounding and other costs. No profitable cycle can be inferred. The preview warns about full-target exposure, bootstrap targets and venue limits. Actual executable levels, cost margin and minimum allocation require the causal plan, side permissions, current holdings and prices. Rejecting €250 outright would incorrectly reject the observed valid subset.

## Architecture and fixes

```mermaid
flowchart LR
  A[Verified market chunks] --> B[Studio preparation]
  B --> C[BacktestEngine]
  C --> D[Fill log and execution events]
  C --> E[Plan epochs and seed intents]
  C --> F[Allocation projection]
  D --> G[Typed grid evidence]
  E --> G
  F --> G
  G --> H[Immutable artifact sections]
  H --> I[SQLite and shared market chunks]
  I --> J[Results API]
  J --> K[Explorer and inspector]
```

```mermaid
flowchart LR
  A[Bootstrap] --> B[One permitted seeded sell]
  B --> C[Blocked exposure]
  C --> D[Transition request]
  D --> E[Outgoing plan cleared]
  E --> F[Replacement funding check]
  F -->|Rejected| G[No active plan]
  G --> H[Retry on later bar]
  H --> F
  F -->|Funded| I[Activate new plan]
```

- **Engine.** engine/engine.py appended bootstrap to fills_log without OrderFilledEvent. The two fills produced only one event. Emitting the missing event fixes the source while preserving count validation. strategy/grid.py now records normalized prices and seed intents. It retains the original epoch reason, counts failed seed admissions and avoids calculating the same candidate twice. The former suppression key compared four fields to seven and could never match. Geometry alone cannot determine affordability.
- **Accounting.** engine/projection_accounting.py routes seeded sales against bootstrap inventory via spot postings. The managed-order projection tracks origin BUYs and paired SELLs. An unmanaged classification here does not mean an invented or external order. Managed FillRecord fee matching remains strict. Per-fill ledger fees remain unavailable for these two spot postings, even though aggregate expense reconciles.
- **Evidence.** research_grid_trade_evidence.py separates planned_prices from managed rung records and preserves validation failures. research_results.py corrects legacy empty-rung coverage at read time. Old markers lack exact fill fields, so no fills are synthesized from anchor IDs, orders or candle crossings. The original managed-order grouping lost plan information before serialization. SQLite and the chart did not discard those fields.
- **Studio.** Updated both generated API contracts. The explorer distinguishes orders, planned lines, managed rungs, boundaries, safety and fills. Failed transitions cap the grid span. Added trade navigation, bounded exact zoom, time labels, close line, fullscreen, searchable paginated event rows, price inspector, activity counts and transition details. Results exposes net and realized P&L, utilization, trades and fee-free comparison. Preflight is explanatory and never changes inputs.

## Standalone and Studio comparison

Studio gridlab_runs._run_engine uses BacktestSpec, _build_config, _build_strategy, a fresh BacktestEngine and an allocation projection. The reproduction used that path, substituting only the verified saved market chunks at the snapshot loader and observing validation calls. Effective values matched the original. The standalone engine is the execution boundary in both paths. Two small direct reference/compiled cases covered bootstrap parity. They do not prove every difference in standalone preparation, full-range mode parity or production job orchestration. The one-reproduction allowance was used for the Studio path.

## Measurements and checks

| Stage | Observed |
|---|---|
| Read and validate saved context | 0.16 s including imports already loaded and SQLite context, no isolated validator timer |
| Check and load market chunks | About 4.9 s within preparation |
| Preparation with classifier | 23.86 s |
| Regime contraction | 12.98 s |
| Grid projection | 5.21 s |
| Replay to evidence | 349.79 s total, approximately 307.74 s remaining for engine and other processing combined |
| JSON serialization and local file write | 3.29 s |
| Isolated artifact publication with verification | 53.89 s |
| Typed section retrieval | 42 ms in process |
| Browser | About 0.70 s to page network idle, including API and rendering. Rendering alone was not isolated. |

All timings are single local observations under concurrent load. The original lifecycle recorded 591 s. Different data preparation and job boundaries prevent a speedup claim.

- Python with pytest -p no:cacheprovider --disable-warnings --tb=short. **69 passed** across test_ticket58_historical_grid.py, test_ticket58_grid_trade_evidence.py, test_ticket57_results_workspace.py, test_ticket15_guarded_epoch_transition.py and test_ticket47_adaptive_grid.py. **7 passed** across test_ticket58_feasibility.py and test_ticket54_research_configuration.py. Pydantic field-shadowing and FastAPI lifespan warnings remain.
- TypeScript app check and Vite build passed. Vitest GridTradeExplorer and ResultsWorkspace passed **70 tests** combined. ResearchConfiguration passed in the earlier two-file run. Used the matching installed Operations Vitest and Babel runtime because the Research package tree lacked transitive dependencies.
- Playwright grid-replay-review.spec.ts passed using GRIDLAB_SPARSE_REPLAY_URL and the local diagnostic result. The test confirms the selected BUY, SELL, exact 400 candles, twelve lines, boundary labels and zero cycles. Separate captures used 1366×900 and 1920×1080 at normal zoom. The before capture used 1440×900. No complete verification gate or live-service checks.
- Updated stale test expectations for structured identity errors, classified days and insufficient coverage. The shared-bar corruption test now binds the same source identity and corrupts the actual stored chunk in a temporary fixture.

## Screenshots

![Saved artifact before changes](test6-before.png)

![Corrected replay with exact active grid](test6-after.png)

[Desktop](test6-desktop.png) · [Bootstrap selection](test6-bootstrap.png)

## Verification matrix

| Capability | Before | Root cause | Fix | Verification | Status |
|---|---|---|---|---|---|
| Bootstrap event | Missing | Log-only write | Emit event | Reference, compiled, annual | Verified |
| Grid geometry | Count only | Managed rows only | Keep normalized prices | 12 lines and price list | Verified for reproduction |
| Old artifacts | False complete rungs | Empty grouping | Read-only unavailable status | Legacy regression | Verified |
| Economic results | Unexplained | Sparse evidence | Ledger and price checks | Same return and drawdown | Reconciled for test6 |
| Inactivity | Hidden retries | Admission failures discarded | Counts, transition reason | Instrumented attempts, recovery test | Partial |
| Paired cycles | Zero | Seeded sale only | Preserve zero | Browser and engine | Verified zero |
| Fill fees | Missing | No managed FillRecord | Preserve unavailability | Aggregate reconciliation | Partial |
| Zoom and selection | Hard to find | Aggregated scale | Exact range and navigation | Real browser | Verified |
| Feasibility | No sizing comparison | Preview gap | Conditional warning | Backend review | Partial |
| Full mode parity | Unknown | Independent runs needed | Focused parity checks | Synthetic modes only | Partial |

## Delivery and remaining work

Ticket 58 remains resolved for its original scope. This follow-up extends it. Implementation commit 490fb82 on codex/ticket-58-evidence-repair, followed by the report and preview refinement. Use git diff --name-only 5393e50..codex/ticket-58-evidence-repair for the complete file manifest. No remote publication.

Prioritize explicit spot-posting fee links, decision evidence for filtered bars, and policy review of UNCERTAIN sells and missed replenishment. Then verify independent standalone mode parity and add the remaining synthetic economic scenarios. The inspector still lacks separate tabs for every dimension, CSV export and calendar presets. Monthly or regime attribution is not a qualification decision. Ticket 136 is marked open and unblocked for performance diagnostics, subject to the existing workload restrictions. No trading authority follows from this report.
