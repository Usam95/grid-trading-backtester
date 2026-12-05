# 133 — Bind Ticket 17 gates to rolling test evidence

**What to build:** Candidate decisions consume Ticket 17 development evidence attributed only to independently executed rolling test folds, with explicit day-count coverage and honest missing-evidence outcomes.
**Blocked by:** None — can start immediately.
**Status:** resolved
**Source:** candidate-selection gate audit S1; validation-and-promotion specification primary regime path.

## Decision
Correct the confirmed whole-development attribution conflict. Training candles may warm causal classifiers and fold-local selection, but may not contribute economic results or counted coverage to rolling test evidence. Keep whole-development replay only as explicitly descriptive evidence. Preserve separate rolling, expanding, and stress paths.
The final promotion specification also requires holdout evidence: this ticket produces development evidence only, never declares the final promotion gate satisfied, and never reads the reserved interval.

## Acceptance criteria
- [x] Reuse canonical fold-local selected configurations, independent activation/state resets, execution semantics, and exact test boundaries; do not filter a continuous training-run ledger to mimic independent test runs.
- [x] Regime economics, applicable adaptation checks, stress comparisons, and concentration inputs declare scope and trace to those test executions. Preserve documented metric definitions; flag net-result versus realized-only attribution discrepancies rather than silently equating them.
- [x] Coverage counts distinct observed classified UTC dates, including zero-exposure dates; gaps/unclassified dates do not count.
- [x] Report proposed-symbol 60 days per trend/volatility class and 20 per cell, plus panel 120 symbol-days per cell across at least three symbols and four test folds. Development insufficiency stays explicit; do not borrow holdout days to satisfy it.
- [x] Candidate admission distinguishes insufficient evidence from a negative measured result and rejects legacy/incompatible scope identities.
- [x] Evidence/job identity versions include changed attribution/coverage semantics; durable progress, cancellation, resume, and existing store remain supported.
- [x] Backend/API/UI convey development-only versus final promotion scope and diagnostic whole-development results accurately.
- [x] Focused deterministic regressions show training-profit/test-loss separation, independent fold state, causal warmup, duplicate-day exclusion, insufficient coverage, and stale evidence rejection.
- [x] Main agent reviewed the affected paths and ran focused verification; no production replay, search campaign, or holdout access was used.

## Answer

Ticket 17 v2 now derives candidate-eligible regime, adaptation, stress, concentration, and invariant evidence from canonical rolling primary test-fold executions. The full-development replay is retained as a descriptive diagnostic and cannot contribute to gates. Coverage uses unique classified UTC test dates and reports the proposed-symbol and cross-symbol minimums. Candidate admission validates rolling source identities, reset proofs, development-only boundaries, and evidence versions; legacy v1 results become stale. Backend projections and the Studio UI identify development evidence, insufficient coverage, separate realized-only/net results, and the unevaluated final-promotion gate.

Focused verification: Ticket 17 panel tests passed except for the pre-existing Ticket 51 regression assertion, which also fails unchanged on `main`; the remaining Ticket 17 assertions passed. Ticket 20 focused checks passed (2), Ticket 59 candidate-evidence checks passed (5), Ticket 60 binding-policy checks passed (17), and Ticket 46 resampling/gap-identity checks passed (3). Ruff check passed. The research-v2 and typed frontend typechecks passed. The research-v2 component unit-test runner could not resolve `@testing-library/react` through the worktree package links, so those UI unit tests are not claimed as passed. The Ticket 17 API module passed earlier in this implementation; its final rerun exceeded the bounded verification interval and was stopped.

No reserved holdout data, production replay, or search campaign was accessed. The Ticket 51 stale assertion is outside this ticket and remains separately tracked.

## Implementation boundary
This is a research-integrity correction, not an instruction to make a candidate pass. If canonical fold outputs lack suitable ledgers, introduce a bounded internal execution seam; avoid a second orchestration or job store. Stop and record a concrete design blocker if this cannot fit one reviewable slice; do not weaken the contract.
