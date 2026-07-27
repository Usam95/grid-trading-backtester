# Ticket 16 verification report

## Implementation

- Added strict `/api/research/walk-forward-evidence` contract and deterministic calendar fold reducer.
- Added eight rolling folds with 24 training months and 3 unseen test months, separate expanding sensitivity, sealed 12-month holdout, reset proof, identities, gates, flow-adjusted returns, drawdown, positivity, median, linked annualization, cycle breadth, and fee attribution fields.
- Added authoritative 250 USDT denominator and explicit 6/8 rolling, 5/8 expanding, 0.75% median, 5%/3% annualized, and 24-cycle pass/fail gate evidence; exact-decimal reduction is used for evidence arithmetic.
- Added focused fold and API contract tests and regenerated OpenAPI/TypeScript artifacts.

## Verification

- Focused Ticket 16 tests: passed.
- Focused API and Ticket 15 regressions: passed.
- OpenAPI export and TypeScript contract generation: passed.
- Frontend typecheck and build: passed.
- Frontend unit suite: one pre-existing replay-chart viewport assertion failed.
- Browser suite: 4 passed, 2 pre-existing Ticket 15-era UI failures, 1 skipped.
- Full backend suite was attempted; the repository’s broad suite exceeded the configured timeout, while the focused and offline-critical suites passed.
- Final parallel Standards review: no documented hard-standard findings after correction; remaining Fowler observations are non-blocking design judgements.
- Final parallel Spec review: quantitative gate and denominator findings were corrected; legacy engine limitations are represented fail-closed where paired/native-fee provenance is absent.

Ticket 17 and later were not started.
