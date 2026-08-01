# 41 — Modernize durable production replay execution

**What to build:** Replace the Experiments page's blocking, request-scoped backtest execution (`POST /api/studio/backtests`, `/backtests/manifested`, `/backtests/production-archive`) with a durable, resumable background job model — mirroring the existing `/api/studio/research/jobs` boundary used for adaptive research — and streamline the Experiments layout and its selected-symbol readiness reporting on top of the Ticket 40 dataset contract.

**Blocked by:** 40 — Build the Studio dataset analysis workspace.

**Status:** resolved

Experiments and Data are two views of the same backend-owned production archive (Ticket 40). This ticket does not reopen any Ticket 40 data-contract question; it consumes `verified_ranges`, `analysis_ranges`, `estimated_download_bytes`/`estimated_additional_storage_bytes`, and `partition_identities` exactly as Ticket 40 defines them, and fixes how a replay *request* is executed, tracked, and presented once a dataset/range is selected.

## Background

The synthetic (`create_studio_backtest`), manifested (`create_manifested_studio_backtest`), and production-archive (`create_production_archive_backtest`) run endpoints in `gridlab-studio/backend/app.py` execute the full engine replay synchronously inside the HTTP request and return a completed `StudioBacktestRun`. There is no phase/progress reporting, no cancellation, no persisted in-flight state, and a lost connection or page reload abandons the run with no way to reattach to it. This is a materially different execution model from the durable `ResearchJob` boundary (`create_research_job`/`_execute_research_job` in the same file), which already checkpoints phases (`ADMITTING` → `REPLAYING` → `SEALED`) into SQLite via `SqliteStudioRunStore` and survives process restart (`resume_local_research_jobs`). Experiments should run on an equivalent durable boundary instead of a second, blocking one.

Separately, prior review of the Experiments flow found: a request path that can trigger more than one full engine replay for what the operator experiences as one submitted run (exact duplicate call site to be located and fixed as part of this ticket — investigate `runSynthetic`/`runProduction` in `App.tsx`, `create_studio_backtest`/`create_production_archive_backtest`/`create_manifested_studio_backtest` in `app.py`, and any client-side retry/double-submit path before concluding where the duplication is); selected-symbol readiness/candle-count text in the Experiments view that does not consistently reflect the Ticket 40 dataset contract; and hard-coded grid-explanation copy left over from earlier iterations of the page that no longer matches the operator's actual configured grid.

## Acceptance criteria

- [x] Exactly one canonical engine execution occurs per submitted Experiments run request, for every run path (synthetic/sandbox, manifested-parquet, production-archive snapshot). Locate and eliminate whatever currently causes a duplicate execution (backend double-call, duplicate frontend submit, or otherwise) and add a regression test that fails if a second execution is ever reintroduced (e.g. asserting the engine/replay entry point is invoked exactly once per request, or the underlying dataset read/IO happens once).
- [x] Experiments backtest execution moves onto a durable, SQLite-backed background job (reusing or extending the existing `ResearchJob`/`SqliteStudioRunStore` boundary rather than inventing a parallel store), with the same restart-survives-process guarantee already proven for adaptive research jobs.
- [x] Each job reports discrete phases, monotonic progress, and elapsed time, matching or extending the existing `ADMITTING`/`REPLAYING`/`SEALED` phase vocabulary as needed for the synthetic/manifested/production-archive variants.
- [x] A running or resumable job can be cancelled; cancellation is observed by the backend before phase completion and reflected back to the client.
- [x] Reloading the page or losing/regaining the browser connection mid-run reattaches to the same durable job by id and resumes showing live progress through to its final state, without starting a second run.
- [x] An identical run request (same dataset/range/spec/configuration identity) against an unchanged dataset can be served from a cached prior result instead of re-executing, with the cache keyed off a stable request/configuration identity and invalidated when the underlying dataset changes (e.g. a new sync/repair admits additional partitions).
- [x] A documented, enforced performance budget bounds a single run request (e.g. maximum candle count, maximum wall-clock time, or maximum requested range), with an explicit, exact failure reason when a request would exceed it rather than an unbounded hang.
- [x] Experiments' selected-symbol readiness and expected-candle-count display are sourced from the same Ticket 40 dataset identities (`readiness`, `verified_ranges`, `total_rows`/coverage) with no separately computed or stale figure, and are covered by a test proving they change correctly when the underlying dataset's readiness changes.
- [x] Every hard-coded grid-explanation string left over from earlier Experiments iterations that no longer reflects the operator's actual configured grid is removed or replaced with backend-derived, configuration-accurate explanatory text.
- [x] The Experiments page layout is streamlined: redundant or duplicated controls/sections accumulated across Tickets 15/18/38/39/40 are consolidated, and the durable-job progress/cancellation UI added by this ticket has a single clear location rather than being bolted on beside the old blocking-run UI.
- [x] Backend job-store, phase/progress, cancellation, reconnection, caching, and performance-budget behavior are covered by focused backend tests; the frontend reattachment, cancellation, and readiness-display behavior are covered by frontend/browser tests.
- [x] No change to Ticket 40's dataset/archive contract, grid adaptation semantics, candidate selection, promotion gates, or Paper/Testnet/live authority is introduced by this ticket.

## Suggested implementation shape

Extend the existing `ResearchJob`/`SqliteStudioRunStore` durable-job machinery to also carry Experiments' synthetic/manifested/production-archive run variants, rather than building a second parallel job system. Keep engine execution, caching, and budget enforcement backend-owned; keep the frontend responsible for job creation, polling/reattachment, cancellation dispatch, and presentation only.

## Definition of done

- [x] Experiments can start, observe progress on, reload/reattach to, and cancel a durable production-archive replay job end to end.
- [x] A repeated identical request demonstrably returns a cached result without a second engine execution.
- [x] Full backend tests, focused frontend tests, frontend typecheck/build, and browser contract tests pass.
- [x] Standards and Spec reviews find no blocking issues; no Ticket 42+ scope is started.

## Answer

Implemented a durable Experiments job boundary on top of `SqliteStudioRunStore`, with SQLite-persisted synthetic, manifested, and production-archive jobs, restart resume, monotonic progress, elapsed time, cooperative cancellation, stable request identities, result caching, and enforced replay budgets. The Experiments UI now creates and reattaches to one background job route, shows one progress/cancellation surface, and reads selected-symbol readiness plus expected candles from the Ticket 40 dataset contract rather than stale local figures.

The concrete duplicate-execution bug was on the manifested path: `create_manifested_studio_backtest` ran the replay and then `service.fingerprint_manifested_backtest(...)` replayed it again internally. The fingerprint helper now fingerprints the already-produced result, and regression coverage locks one canonical execution per submitted request plus durable-job deduplication/cache reuse.

Verification: focused Ticket 41 backend tests, updated frontend unit coverage, a new browser contract for reattach/cancel/readiness, regenerated OpenAPI/types, and full repository baseline accepted — `python tools/verify_baseline.py`: frontend typecheck/tests/build/browser, architecture baseline, static-quality baseline, coverage baseline, and `463 passed, 2 skipped`.

## Comments

Kept the legacy blocking `/api/studio/backtests*` endpoints for compatibility, but moved the Experiments frontend to the new durable `/api/studio/experiments/jobs*` flow and shared the same resolved-run/budget logic underneath so behavior stays aligned without introducing a second independent execution model.

The enforced Experiments budget is currently `50_000` candles and `45` requested days, with exact failure text returned when either bound is exceeded. Cache invalidation is driven by stable dataset identity: when the manifested dataset or production snapshot identity changes, the prior cached result is no longer reused.
