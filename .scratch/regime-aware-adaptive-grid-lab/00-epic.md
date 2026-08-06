# Epic: Regime-aware Adaptive Grid Lab

## Status

`needs-triage`

## Labels

`needs-triage`, `ready-for-agent`

## Objective

Build a new Studio workflow for configuring, running, and analysing a true regime-aware adaptive grid on backend-owned verified production candles, while preserving the existing Experiments workflow as an unchanged baseline.

## User outcome

The user can select an available verified production symbol and range, request missing archive data through the existing download/readiness workflow, configure a past-only regime-aware grid, run a deterministic replay, and inspect why every grid-plan epoch transition was accepted, rejected, or safety-blocked.

## Non-negotiable boundaries

- Existing Experiments UI and behavior remain unchanged.
- The new workflow is additive and opt-in.
- Backend/domain code owns dataset identity, readiness, replay, calculations, evidence, and gate outcomes.
- The browser renders typed results and does not calculate financial metrics or invent dataset availability.
- No Paper, Testnet, or live authority is created by this epic.
- The execution classifier is distinct from the existing research regime classifier.
- Every adaptive decision is past-only and reproducible.

## Required capabilities

1. Dataset/symbol/range selection using the same verified archive workflow as Experiments.
2. Regime-aware configuration with all material parameters visible and configurable in Grid Lab.
3. EMA/EMA-slope, RSI, ADX, ATR, and volatility evidence.
4. Persistent regime classification: `RANGE_NORMAL`, `RANGE_HIGH_VOLATILITY`, `TREND_UP`, `TREND_DOWN`, `UNCERTAIN`.
5. Minimum epoch age, cooldown, and material-change gates.
6. Guarded epoch transitions with cancellation, late-fill reconciliation, inventory accounting, and replacement activation.
7. Backend-owned transition and run evidence.
8. New Grid Lab analysis view with baseline comparison.
9. Regression protection for existing Experiments.

## Definition of epic done

- All child tickets are complete and their acceptance evidence is recorded.
- Existing Experiments regression tests pass without requiring behavior changes.
- A clean verified production dataset can be selected in Grid Lab.
- A missing dataset range follows the existing readiness/download path.
- A complete regime-aware replay produces backend-owned configuration, classifier, transition, inventory, and economic evidence.
- No overlapping grid-plan epochs can occur.
- `TREND_DOWN` blocks exposure-increasing orders by default.
- `UNCERTAIN` fails closed by default.
- The new workflow is documented as research evidence, not proof of profitability.
- The experiment matrix compares fixed, legacy adaptive, and regime-aware modes.

## Child tickets

- `10` Dataset selection and archive readiness
- `11` Typed regime-aware configuration contract
- `12` Studio Grid Lab shell and configuration UI
- `13` Past-only indicator snapshot and regime classifier
- `14` Persistence, transition gates, and regime actions
- `15` Guarded epoch-transition integration
- `16` Backend evidence and replay result contract
- `17` Grid Lab analysis and baseline comparison
- `18` Tests, fixtures, and compatibility verification
- `19` Documentation, experiment protocol, and rollout checklist
