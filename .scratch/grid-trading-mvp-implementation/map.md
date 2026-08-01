# Grid trading MVP implementation map

## Decisions so far

- Ticket 38 — Studio workflow hierarchy: experiments own setup and result interpretation; Runs, Compare, Data, Research jobs, and Evidence & audit are separate customer-facing research destinations.
- Ticket 39 — Evidence & audit consumes Ticket 16 walk-forward and Ticket 17 panel/regime/stress artifacts without duplicating backend decisions or granting promotion authority.
- Ticket 40 — Data becomes a typed, backend-owned dataset browser and analysis workspace with verified symbol/range selection, bounded price analytics, transparent readiness, and a future analytical regime-overlay seam.
- Ticket 18 — Candidate selection is reduced to bounded deterministic development search plus a separate read-only Studio handoff artifact; advanced Sobol/plateau optimization is deferred.
- Ticket 18 implementation — resolved by the deterministic candidate-selection backend and read-only Studio handoff in `77b72c2`; Ticket 20 remains blocked by Ticket 19.
- Ticket 40 implementation — resolved by the dataset workspace and Studio hardening series from `d1cc944` through `f4026f4` plus the 2026-07-30 handoff follow-up: Data and Experiments share one archive inventory, descriptive/strict boundaries stay explicit, storage accounting is split honestly, and refresh/synchronize paths re-read the archive without restart.
- Ticket 19 implementation — manifested native `1s`/trade evidence, conservative deterministic trade replay, derived-only `30s` diagnostics, and development fidelity reporting are resolved; Ticket 20 is now unblocked.
- Ticket 20 implementation — resolved by the atomic minute/event holdout evaluator, holdout-consumption/runner-up protection, and the Prepare/Seal/Transfer/Verify-Admit `SQLiteHoldoutPackageStore` boundary in `gridlab.research.holdout_package`, with a read-only Studio handoff review section and no Paper-start authority; full repository baseline (`python tools/verify_baseline.py`) accepted.
- Ticket 41 implementation — resolved by the durable Experiments-job boundary in `SqliteStudioRunStore`: one canonical execution per request, restart resume, progress/phases/elapsed time, cooperative cancellation, reattach-by-job-id, cache reuse keyed by stable request+dataset identity, a bounded 50,000-candle/45-day replay budget, Ticket 40-backed readiness and expected-candle display, and one consolidated Experiments progress surface; the old blocking backtest endpoints remain only as compatibility wrappers over the shared execution path.
