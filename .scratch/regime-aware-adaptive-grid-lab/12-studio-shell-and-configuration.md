# REGIMEGRID-12 — Grid Lab shell and configuration UI

## Status

`resolved`

## Blocked by

`10-dataset-selection-and-readiness.md`, `11-typed-configuration-contract.md`

## Can run in parallel with

`13` after shared types are stable

## Objective

Create a separate Grid Lab workflow containing dataset selection and every regime-aware configuration field.

## Scope

- New navigation entry and route.
- Dataset selector matching Experiments.
- Grouped configuration form.
- 1-minute bar-to-duration explanations.
- Validation and warning presentation.
- Submit disabled until dataset and configuration readiness gates pass.

## Explicit non-scope

- Do not modify existing Experiments components or route behavior.
- Do not calculate authoritative metrics in React.
- Do not display fabricated regime or transition evidence.

## Acceptance criteria

- User can select symbol and verified range before configuring the grid.
- User can configure all material classifier and transition parameters.
- The payload contains dataset identity and effective configuration inputs.
- Unsupported or unsafe combinations are clearly explained.
- Existing Experiments browser tests remain green.

## Required tests

- Component tests for conditional fields and validation.
- Browser test for symbol/range selection.
- Browser test proving Experiments remains reachable and unchanged.
- Request payload contract test.

## Done when

The complete new workflow is configurable in Studio without requiring changes to the existing Experiments experience.

## Answer

Implemented additively in `gridlab-studio/frontend-typed/src/App.tsx` (new
`"grid-lab"` `ResearchView` union member, nav link, and conditional render
only — no existing view/route logic altered) plus a new
`src/gridlab/GridLabPanel.tsx` component reusing the ticket-10/-11 backend
contracts (`selectGridLabDataset`, `StudioConfiguration.regime_defaults`).
The panel: fetches configuration/archive via the existing typed client,
lets the operator pick a symbol and verified range before any grid
configuration is enabled, exposes every classifier/gate/action-policy
field from the ticket-11 typed contract with backend-sourced warnings, and
disables submission until dataset readiness and configuration validity
both pass. No financial metrics are computed in the browser — only a
backend-supplied byte count and a pure bar-count→duration unit conversion.

New/updated tests: `src/GridLabPanel.test.tsx`, `src/App.test.tsx`
(extended), `tests/browser/ticket-12-grid-lab-shell.spec.ts`.

### Independent verification (orchestrator)

- Diff review: `App.tsx` change confirmed cleanly additive; no existing
  Experiments view/route/logic touched.
- `pnpm run typecheck` — passed.
- `pnpm run test` — 52/52 passed (48 pre-existing + new Grid Lab tests),
  no regression.
- `pnpm run build` — succeeded.
- `pnpm exec playwright test tests/browser/ticket-12-grid-lab-shell.spec.ts
  tests/browser/migrated-backtest.spec.ts` — **initially 1 failed, 3
  passed** on my first independent run (`#grid-lab-heading` never
  appeared). Root cause: the Playwright harness serves the *committed*
  `gridlab-studio/frontend-typed-dist` build (via
  `tools/run_studio_for_browser.py`), not a dev server. I had reverted an
  incidental `frontend-typed-dist` diff from an earlier verification
  build, believing it was noise from my own `pnpm run build` run — that
  revert silently stripped the ticket-12 feature back out of the served
  bundle. This was an orchestrator process error, not a defect in the
  implementer's diff. After rebuilding (`pnpm run build`) and re-running,
  **all 4 tests passed** (`ticket-12-grid-lab-shell.spec.ts` 2/2,
  `migrated-backtest.spec.ts` 2/2, confirming Experiments remains green).
  The refreshed `frontend-typed-dist` output is included in the working
  tree as part of this ticket, consistent with the existing
  tracked/committed convention for that directory.
- Process correction: `frontend-typed-dist` must be rebuilt before any
  Playwright run whenever frontend source changes, and must not be
  reverted as "incidental" without first confirming it doesn't carry a
  real feature.
