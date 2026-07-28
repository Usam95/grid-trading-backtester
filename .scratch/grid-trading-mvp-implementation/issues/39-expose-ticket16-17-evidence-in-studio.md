# 39 — Expose Ticket 16 and 17 evidence in Studio

**What to build:** Add a typed, evidence-first Studio workflow that runs and presents Ticket 16 walk-forward evidence and Ticket 17 panel/regime/adverse-execution evidence without duplicating backend calculations or granting promotion authority.

**Blocked by:** 16, 17, 38

**Status:** resolved

- [x] Evidence & audit exposes separate Walk-forward and Panel & regime robustness views using the existing research workspace boundary.
- [x] The typed Studio client consumes both backend evidence endpoints and preserves generated OpenAPI types without hand-written duplicate result models.
- [x] Ticket 16 setup shows the selected strategy, dataset, objective, candidate space, common allocation denominator, eight rolling folds, expanding sensitivity, and fail-closed validation policy before execution.
- [x] Ticket 16 results show rolling primary and expanding sensitivity separately, exact fold dates and identities, reset proof, flow-adjusted results, drawdown, completed cumulative paired cycles, fees, gates, and failure reasons.
- [x] Ticket 17 cannot run without a selected Ticket 16 artifact and shows panel breadth, proposed-symbol status, nine analytical regime cells, five separate adaptation states, concentration, attribution, five adverse settings, combined stress, invariants, and exact gate reasons.
- [x] Fixture/development evidence is visibly distinguished from dataset-backed evidence; the Studio never presents bounded fixtures as promotion evidence.
- [x] Evidence identity, upstream artifact identity, dataset identity, configuration identity, status, freshness, and stable failure reasons remain visible and URL-addressable.
- [x] React code performs presentation only; all calculations, gate decisions, regime classification, and selection remain backend-owned.
- [x] Bounded endpoint execution is wired through the typed ResearchPort; reconnectable long-running execution remains owned by the existing Research job boundary.
- [x] API, client, component, accessibility, deterministic fixture, and browser contract tests cover both workflows and hard-gate failures.
- [x] No automatic candidate selection, promotion, Paper activation, live activation, or Ticket 18+ UI is introduced.

## Answer

Implemented the Ticket 16/17 Evidence & audit Studio workflow. The typed ResearchPort now consumes both evidence endpoints. Evidence & audit presents the eight-fold walk-forward policy/results and unlocks Ticket 17 only after Ticket 16 evidence is loaded; the robustness view presents panel breadth, nine analytical cells, five adaptation states, stress, economics, and authority boundaries. Added deterministic component and browser contract fixtures, regenerated frontend build output through the normal build, and preserved backend-owned calculations and gates.

Verification: frontend typecheck, 10 frontend unit tests, production build, Ticket 16/17 backend API contract tests, diff checks, and the targeted Playwright browser contract test pass.

Follow-up fix: the Studio now fails closed for the default synthetic 300-bar sandbox. Ticket 16/17 actions remain disabled until a non-empty calendar-backed evidence dataset is selected, preventing the backend’s incomplete-calendar error from being surfaced as a runtime failure. Regression coverage now includes 10 frontend tests and the browser readiness guard.
