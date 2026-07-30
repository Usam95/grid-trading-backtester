# 38 — Reorganize Studio around setup, results, and research workflows

**What to build:** Give customers a clear experiment journey in Gridlab Studio: choose the kind of experiment, prepare the market and strategy inputs, review the assumptions, run the backtest, understand the result, and continue into comparison or research without treating every stage as one endless page.

**Blocked by:** None — can start immediately

**Status:** resolved

- [x] The Experiments page presents a clear choice between verified production replay and synthetic sandbox, with the selected mode and next action obvious.
- [x] Setup information is organized as a visible sequence of data, strategy, costs/safety, and review stages; irrelevant scenario inputs are not shown for the selected mode.
- [x] The primary run action and a compact configuration summary remain visible without requiring the customer to scroll through evidence and explanations first.
- [x] A completed run presents its verdict, headline metrics, chart, explanation, provenance, and limitations as a result-focused hierarchy separate from setup controls.
- [x] Adaptive research jobs and historical research results are reachable as a separate research workflow rather than appearing as an indistinguishable continuation of one backtest result.
- [x] Navigation uses customer-facing concepts for experiments, runs/comparison, data, research jobs, and evidence while preserving the Operations workspace boundary.
- [x] Browser workflows and frontend tests cover the staged setup, run/result transition, navigation, and responsive hierarchy.

## Answer

Implemented the Studio information architecture around Experiments, Runs, Compare, Data, Research jobs, and Evidence & audit. Setup now has explicit stages, mode-specific fields, a sticky run summary/action, and a result-focused transition. Research jobs are isolated behind their own route, while the Operations workspace remains a separate boundary. Browser coverage now verifies navigation and mobile hierarchy.

Verification: frontend typecheck, 8 unit tests, production build, and migrated experiment/production browser flows pass. The legacy Ticket 15 evidence-selector assertion remains blocked by the existing persisted fixture lacking a Cumulative buy fill button.

## Follow-up specification — 2026-07-30

The original workflow reorganization is preserved as delivered, but the production-replay audit found that the setup still repeats information, mixes global archive state with selected-run readiness, shows unrelated hard-coded canonical evidence, and leaves long replays inside one synchronous browser request. The following criteria supersede the affected presentation and execution details without changing the Research/Operations authority boundary.

- [ ] Use one ordered production-replay flow: mode → selected local symbol and validation → strict replay interval → strategy/cost/safety inputs → concise review → durable run status → result.
- [ ] Read production inventory exclusively from the Data archive contract. Show eligible catalog symbols, tracked datasets, fully synchronized datasets, actual stored bytes, and estimated additional pending storage as separately named values.
- [ ] Show selected-symbol readiness independently from global archive status. A global `pending` archive does not make a complete selected symbol appear pending.
- [ ] Show archive-total candles separately from the exact selected-interval candle count. Allow any UTC sub-interval wholly contained by one backend-owned gap-free replay range.
- [ ] Keep archive acquisition, synchronization, repair, and global maintenance in Data. Experiments provides a `Manage data` link and may expose selected-run provenance through progressive disclosure.
- [ ] Remove repeated symbol/range/storage summaries and the redundant editable production symbol field inside strategy settings. Configuration groups size to their content rather than inheriting empty equal-height rows.
- [ ] Replace passive sticky setup guidance with a compact, non-obscuring run/job bar containing the selected symbol, interval, candle count, duration class, and primary action.
- [ ] Present fees and stop loss as percentages with exact backend values available as supporting evidence.
- [ ] Keep every ladder preview, suggested-grid explanation, summary, request, result, and evidence card on the same selected configuration identity. Do not show the hard-coded `BTCEUR` / `100 EUR` / five-rung canonical example as an explanation for another symbol or draft.
- [ ] Execute each production replay once and derive its fingerprint from the completed result. Add a regression test proving that one request invokes the simulation exactly once.
- [ ] Run full-history production replay as a durable reconnectable Research job with persisted phases, timestamps, progress/candle counts, elapsed time, cancellation, error evidence, and final run identity.
- [ ] Preserve and reopen completed results after navigation, refresh, browser closure, or client disconnect without rerunning them.
- [ ] Meet the root-spec local performance budgets or show recorded phase timings and an honest pre-run duration class. Identical immutable result identities should use the result cache.
- [ ] Keep ladder endpoint markers visible and verify desktop, narrow viewport, `200%` zoom, keyboard reading order, and long-label layout without clipped controls or obscured content.

**Follow-up status:** specified; implementation pending.
