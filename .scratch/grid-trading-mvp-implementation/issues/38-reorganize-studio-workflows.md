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
