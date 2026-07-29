# 40 — Build the Studio dataset analysis workspace

**What to build:** Extend the Research → Data destination from a provenance summary into a backend-owned dataset browser and analysis workspace. An operator must be able to choose an actually available historical symbol and verified range, inspect its data quality and coverage, visualize the price path and derived descriptive statistics, and receive exact readiness/blocking reasons. The design must prepare a stable seam for later past-only trend/volatility regime overlays without coupling analytical labels to grid adaptation or trading authority.

**Blocked by:** 38, 39

**Status:** ready-for-agent

Current local-data fact to preserve: the production archive currently exposes seven symbols (`BNBEUR`, `BTCEUR`, `DOGEEUR`, `ETHEUR`, `PEPEEUR`, `SOLEUR`, `XRPEUR`). The frontend/test fixture count of ten is not authoritative. The current archive may be `BLOCKED`; the UI must show the backend status and exact blocking reasons rather than inventing availability.

## Acceptance criteria

- [ ] Replace the Data-page summary-only view with a typed symbol/dataset browser showing only backend-reported datasets, dataset identity, symbol, quote asset, interval, coverage, row/partition counts, verified ranges, quality findings, readiness status, and exact blocking reasons.
- [ ] Allow the operator to select one symbol and one verified historical range, preserving the selected dataset identity and range identity in all subsequent analysis requests and reports.
- [ ] Add a backend-owned dataset-analysis contract for the selected dataset/range. It MUST return stable serializable artifact/report identities, dataset/configuration identities, freshness/status, coverage, quality, and exact failure reasons.
- [ ] Provide a deterministic analysis view with downsampled OHLC/price data, volume, normalized performance, returns, drawdown, rolling volatility, high/low range, and buy-and-hold/base-appreciation attribution. The browser MUST render backend results and MUST NOT recalculate financial metrics.
- [ ] Keep one-minute source data and chart payload sizes bounded through backend-selected resampling/downsampling while preserving the exact source range and analysis profile identities.
- [ ] Fail closed for strict replay evidence when the archive is pending, blocked, incomplete, gapped, stale, or lacks a continuous verified range. For descriptive Data-workspace analysis, admit every checksum-valid official candle, exclude malformed rows, preserve source gaps as explicit quality findings, and never interpolate or invent candles.
- [ ] Preserve a future-ready optional regime-overlay schema with timestamped segments, analytical regime label, trend/volatility measurements, confidence/uncertainty, and classifier identity. Regime overlays MUST be explicitly analytical and MUST NOT change grid orders, adaptation states, candidate selection, or promotion gates.
- [ ] Keep the future analytical regime labels separate from the five trading grid adaptation states and from Ticket 16/17 evidence authority.
- [ ] Add deterministic bounded fixtures and test-driven coverage for symbol listing, dataset selection, range validation, quality/blocking states, analysis artifact reproducibility, downsampling, attribution, API/report serialization, and browser visualization seams.
- [ ] Regenerate and validate typed frontend contracts from the backend schema. Do not introduce hand-written duplicate backend result models.
- [ ] Add a clear Studio `Data analysis` seam suitable for a later regime-overlay ticket; do not implement grid adaptation, candidate search, promotion, or live/Paper/Testnet controls in this ticket.
- [ ] Add bounded Binance production-history acquisition to the Data section: preview official source objects, show the preview identity and estimated size, reuse the backend download/checksum/continuity verification and immutable-manifest admission flow, and show the resulting dataset and manifest identities. Unverified data MUST NOT become selectable evidence.
- [ ] Make selected-symbol full-history download the primary Data workflow. Show official coverage separately from local downloaded analysis coverage, expose downloaded/pending monthly partitions and planned storage/download size, and allow the operator to download every available official 1-minute candle for the selected symbol before analysis. All-symbol synchronization remains a secondary action.
- [ ] Expose backend validation results per symbol/dataset (rows, gaps, duplicates, ordering, invalid records, verified/blocked partitions, and the checks performed) without leaking unrelated archive failures into a clean symbol’s readiness.
- [ ] Allow analysis start/end selection anywhere inside a verified local window and show professional price/volume charts plus source-row, returned-point, downsampling, statistics, and reproducible artifact/report metadata.

### Data acquisition clarification — 2026-07-28

The Data section is the operator entry point for research-data acquisition as well as analysis. It reuses the existing backend-owned Binance production preview/import path; the browser does not download, verify, normalize, or admit market data itself. Controls remain bounded by backend acquisition limits and surface exact failure reasons.

The two range controls have distinct purposes: `Downloaded analysis range` contains every admitted checksum-valid official candle and may include explicitly reported source gaps; it is used by `Inspect and analyze interval`. Strict replay ranges remain a separate gap-free backend contract. The acquisition start/end fields are a separate bounded repair request for Binance production 1-minute candles. Full-history archive synchronization is stored below `GRIDLAB_STUDIO_PRODUCTION_ARCHIVE` (default `.studio/production-archive`) and is referenced by dataset identity; targeted bounded admission remains below `GRIDLAB_STUDIO_DATASETS` (default `.studio/datasets/<dataset_id>/`).

Archive-level quarantine must not make every symbol appear blocked. Each dataset’s analysis readiness is derived from its own active checksum-verified partitions and downloaded analysis ranges; gaps and excluded malformed rows produce `partial` validation with exact findings, while duplicates, out-of-order evidence, checksum failures, and missing local files remain blocking. Strict replay eligibility continues to use only continuous zero-finding verified ranges.

## Suggested implementation shape

Use a deep backend dataset-analysis module behind a small typed interface, for example a dataset listing/manifest read and a selected-range analysis request. Keep archive loading, quality checks, resampling, metric calculation, artifact identity, and optional regime segmentation in the backend. Keep the frontend responsible for selection state, rendering, loading/error states, and transparent provenance presentation.

## Definition of done

- [ ] The Data page can demonstrate selection and analysis of every currently admitted local symbol that has a verified range.
- [ ] The page visibly distinguishes real admitted data, incomplete/blocked data, and bounded development fixtures.
- [ ] Exact artifacts and report identities are visible and reproducible.
- [ ] Full backend tests, focused frontend tests, frontend typecheck/build, browser contract tests, deterministic replay tests, and API/report artifact tests pass.
- [ ] Standards and Spec reviews find no blocking issues; Ticket 41+ work is not started.
