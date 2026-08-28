# 55A — Harden benchmark project isolation and identity semantics

**Type:** bug-fix
**Status:** resolved
**Blocked by:** 55 — Store and reuse identified benchmark results

## What to fix

Clean up the first Research Studio V2 benchmark implementation before Ticket
56. Active project pages must contain only the selected project's benchmark
evidence. Benchmark identities must describe the inputs actually used by the
canonical execution path, and comparison must fail closed while selected
artifacts are still pending or missing. Project-bound data/configuration and
benchmark job access must be ownership-checked by the backend.

## Scope

1. Stop injecting the unrelated imported XRPEUR legacy artifact into every
   project's active benchmark catalogue. Keep the historical record available
   only through an explicit audit/history surface, not as an active project
   benchmark.
2. Align benchmark execution and identity for calibration/evaluation windows,
   starting holdings/bootstrap policy, fee/slippage assumptions, and common
   allocation. Buy-and-hold must use the same declared acquisition cost model
   as the project assumptions.
3. Make comparison require every selected artifact to be present, completed,
   and eligible; return exact pending/missing/ineligible reasons.
4. Reject foreign data selections/configurations during benchmark binding and
   provide project-scoped benchmark job listing/detail/cancellation paths (the
   legacy global paths may remain compatibility wrappers but must not bypass a
   supplied project scope).

## Acceptance criteria

- [x] A project's active catalogue does not include historical artifacts from
  another symbol/project; the historical XRPEUR audit record is not deleted.
- [x] Benchmark requests seal the actual allocation, starting holdings and
  bootstrap/cost/execution assumptions used by the worker.
- [x] Calibration inputs are represented consistently with the declared
  evaluation window; no future evaluation candle can influence fixed bounds or
  legacy warm-up state.
- [x] Buy-and-hold applies the declared taker fee and acquisition slippage and
  exposes the resulting cost evidence.
- [x] Comparison is false while any selected artifact is missing, pending,
  failed, incomplete, or ineligible, with machine-readable reasons.
- [x] Foreign project references and cross-project job access are rejected by
  backend route tests.

## Verification

Run the focused benchmark integrity tests and the existing Ticket 55 suite.
Do not run the full repository gate unless a release/merge verification is
requested.

## Required branch and commit

- Feature branch: `codex/ticket-55a-benchmark-integrity-cleanup`
- Commit message: `fix(research): harden benchmark integrity and project scope`

## Answer

Implemented and verified on `codex/ticket-55a-benchmark-integrity-cleanup`.

The active benchmark catalogue is now isolated to the project's bound
selection. It no longer injects the global XRPEUR historical import on every
project page; the immutable audit record remains retained by the durable
registry for an explicit history/audit surface. Catalogue and repeat-bind
lookups accept either the selected artifact id or its exact cache key without
opening the catalogue to unrelated artifacts.

Benchmark requests now seal the positive common quote allocation, quote asset,
starting base/quote holdings, bootstrap policy, fees, fill/slippage, and venue
rules used by the worker. The worker fails closed when the request allocation
does not match the bound configuration's initial quote allocation. Fixed-grid
bounds are derived only from the past calibration records; adaptive legacy
execution receives those same past-only records solely as indicator warm-up
history while execution metrics use the later evaluation records. Buy-and-hold
uses the declared taker fee and spread/impact acquisition adjustment and
returns acquisition price, slippage fraction, and fee evidence.

Comparison now requires every selected id to be present and every selected
artifact/job to be completed and eligible. Missing, pending/failed lifecycle,
non-completed artifact, ineligible, and identity-dimension failures are
returned as machine-readable mismatch keys. Data/configuration ownership is
checked before binding and again at worker resolution. Benchmark job list,
detail, and cancellation routes accept a project scope; Research Studio V2
always supplies it, while the existing unscoped functions remain compatibility
wrappers for Classic callers.

Evidence: the focused Ticket 55A plus Ticket 55 suites passed `18` tests;
canonical adaptive/range regression modules passed `81` tests; Ruff passed on
all changed Python files; Research Studio V2 typecheck passed; Vitest passed
`42` tests; and the Research Studio V2 production build passed. OpenAPI was
re-exported for both typed Studio frontends and contracts regenerated. Known
warnings are the existing Pydantic `schema` shadow warnings, FastAPI
`on_event` deprecation, and the short synthetic annualization overflow warning.
The full repository baseline gate was not run because release verification was
not requested.
