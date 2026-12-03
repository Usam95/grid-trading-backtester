# 116 — Inventory production archive readiness before research restart

**Type:** production data / archive readiness / research integrity

**System topic:** Metadata-only inventory and repair planning for the available
production archive before new research is restarted after integration.

**What to build:** Add an authoritative, metadata-only assessment of the
backend-owned production archive, with an actionable per-symbol repair plan and
strict replay readiness. Use existing archive manifests, indexes, catalog
metadata, checksums, and quality records. Do not read candle/trade values,
delete or rewrite admitted datasets, or launch research. This ticket produces
the evidence and repair plan; any data acquisition or subsequent research run
requires its own explicit operator decision.

**Blocked by:** 46, 114 (resolved/integrated).

**Blocks:** Restarting research against the production archive until the
metadata inventory is current and its repair plan has been reviewed.

**Status:** claimed

## Required inventory

- Report every available production symbol from backend-owned archive metadata;
  do not infer availability from a frozen UI list.
- For each symbol, report earliest/latest available interval, total duration,
  month/day partition coverage, missing partitions, gaps and quality findings,
  checksum/verification state, and strict replay readiness with exact reasons.
- Keep descriptive-analysis coverage distinct from continuous strict-replay
  readiness. An archive-wide pending/blocked condition must not contaminate a
  symbol whose own data is ready.
- Report actual admitted bytes separately from estimated pending/download and
  storage bytes. Never present estimates as acquired storage.
- Bind each row and report to stable source, dataset, manifest, partition, and
  metadata snapshot identities, including official source/provenance and the
  observation time. Make stale or conflicting metadata explicit.
- The inventory must not open or decode market-value columns. It may read
  bounded archive metadata and verification/quality summaries only.

## Repair planning

- Produce a deterministic, bounded per-symbol plan for missing, pending,
  checksum-invalid, or metadata-inconsistent partitions, with source identity,
  expected byte/storage estimates, and the exact operation needed.
- Distinguish metadata reconciliation from downloading/admitting new bytes.
  Never delete or overwrite a valid admitted partition as a planning shortcut.
- Keep the plan reviewable and stale when its source snapshot changes. Do not
  execute acquisition, mutate the archive, or restart/replay historical research
  in this ticket.
- Preserve existing research artifacts, audit findings, and candidate/decision
  records unchanged. This inventory does not invalidate, rewrite, or requalify
  those records.
- Do not choose the future research decision procedure, candidate policy, or
  research window. The user will choose the new research decision process after
  integration and review of this inventory/repair plan.

## Acceptance criteria

- [ ] A metadata-only service/API returns per-symbol available duration and
      coverage, admitted bytes, separate pending estimates, gap/quality state,
      and strict replay readiness with exact blockers.
- [ ] Source, dataset, manifest, partition, and snapshot provenance are explicit
      and deterministically bound; stale/conflicting metadata fails closed.
- [ ] Descriptive availability and strict replay readiness remain independent,
      and a blocked symbol does not incorrectly block clean symbols.
- [ ] A deterministic repair plan identifies the affected partitions and
      operations without executing them, deleting data, or altering admitted
      datasets.
- [ ] Behavior tests use metadata fixtures with materially different coverage,
      admitted bytes, pending estimates, gaps, verification states, and source
      identities; assert that inventory/readiness/repair plans change correctly.
- [ ] A guard test proves the inventory does not call candle/trade value
      loaders, read market-value columns, or launch a research job.
- [ ] Existing historical research records remain byte-for-byte untouched, and
      no research restart or decision-process selection is performed.

## Non-goals

- No market-value inspection, backtest, replay, candidate selection, promotion,
  holdout evaluation, or profitability claim.
- No archive deletion, rewrite, synchronization, download, or repair execution.
- No new research decision process; that choice belongs to the user after
  integration and inventory review.

## Verification

Run the focused backend metadata-inventory and archive-readiness behavior tests
only. Verify the guard test and inspect the resulting diff for changes outside
the new inventory contract/tests and this ticket/map.

## Progress (2026-12-03)

The first backend slice adds a read-only metadata inventory route, distinct
analysis and strict-replay readiness, provenance and byte accounting, and an
advisory per-symbol repair plan. Focused metadata/route-function tests passed
5/5; Ruff and `git diff --check` passed. A read-only probe of the persisted
archive index returned ten symbols, stale metadata, and 89 advisory repair
rows; it opened no market-value files. The TestClient route test hung in this
environment, so the passing route check invokes the endpoint function and
validates its typed response; an HTTP-level route check remains outstanding.
On-disk manifest/checksum verification, a current metadata refresh, and any
repair execution remain outstanding. No acceptance criterion is claimed yet.
