# REGIMEGRID-10 — Dataset selection and archive readiness

## Status

`resolved`

## Blocked by

`00-epic.md`

## Can run in parallel with

`11`, `19` documentation skeleton

## Objective

Add dataset selection to Grid Lab using the same backend-owned verified production archive and readiness/download contracts used by Experiments.

## Scope

- Symbol search and production-symbol selection.
- Verified local range selection.
- Availability summary: verified candles, date range, partitions, stored bytes, readiness status.
- Missing-range/download readiness action using the existing job and archive boundary.
- Dataset identity and selected range included in the Grid Lab request.
- Clean separation between selected data, pending data, and estimated download/storage requirements.

## Acceptance criteria

- Grid Lab can select the same available symbols and verified ranges shown by Experiments.
- The selected dataset identity is backend-owned and reproducible.
- A not-ready range cannot be submitted as strict replay.
- Missing data follows the existing resumable download/readiness workflow.
- The browser does not invent availability or calculate expected candles.
- Existing Experiments dataset behavior remains unchanged.

## Required tests

- Route/API contract tests for symbol and range selection.
- Readiness states: ready, pending, blocked, unavailable.
- Dataset identity mismatch rejection.
- Regression tests proving existing Experiments selection still works.

## Done when

The new Grid Lab can reliably choose the exact verified production data that will run, or clearly explain why it cannot run yet.

## Answer

Implemented a new Grid Lab dataset-selection contract at `/api/studio/gridlab/datasets/selection` that reuses the existing archive/catalog boundaries, returns backend-owned deterministic identities, surfaces ready/pending/blocked/unavailable readiness, rejects strict replay on non-verified ranges, and points missing data to the existing archive-sync job workflow. Verified with the new ticket10 pytest file and the full `gridlab-studio/tests` suite.

Verified independently by the orchestrator (Sonnet 5): reviewed the full
`app.py`/`schemas.py` diff — new route only, no existing route signatures
changed; reuses `StudioCatalogRepository`, `StudioDatasetRepository`,
`StudioProductionPanelRepository`, and `DatasetAnalysisService` (no second
dataset/job store introduced); `actual_admitted_bytes` and
`estimated_pending_download_bytes`/`estimated_pending_storage_bytes` kept as
distinct fields per `AGENTS.md`; `strict_replay` on a non-ready range raises
HTTP 400 pointing at the existing
`/api/studio/archives/binance/eur/synchronize/jobs` path (no new download
mechanism). Re-ran `gridlab-studio/tests -k "ticket10 or gridlab_dataset or
readiness or regime"` (11 passed) and the full `gridlab/tests
gridlab-studio/tests` suite (all dots, 2 skips, 0 failures/errors) —
Experiments-facing routes/tests unaffected. No frontend changes in this
ticket, so no browser-side calculation was introduced.
