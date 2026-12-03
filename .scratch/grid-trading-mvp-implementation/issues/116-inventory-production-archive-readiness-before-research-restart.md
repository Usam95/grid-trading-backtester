# 116 — Inventory production archive readiness before research restart

**Type:** production data / archive readiness / research integrity

**System topic:** Production archive inventory, bounded repair execution, and
readiness evidence before new research is restarted after integration.

**What to build:** Add an authoritative assessment of the backend-owned
production archive, with an actionable per-symbol repair plan, explicit
identity-bound repair execution, and strict replay readiness. Use existing
archive manifests, indexes, catalog metadata, checksums, quality records, and
the canonical archive synchronization path. Do not decode candle/trade values,
delete admitted datasets, or launch research. Repair execution is a separate
explicit operator action; subsequent research still requires its own decision.

**Blocked by:** 46, 114 (resolved/integrated).

**Blocks:** Restarting research against the production archive until the
metadata inventory is current and its repair plan has been reviewed.

**Status:** resolved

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
- Keep the plan reviewable and stale when its source snapshot changes. Execute
  only explicitly selected symbol repairs through the existing durable archive
  sync path, with idempotent reuse of valid admitted partitions. Do not restart
  or replay historical research in this ticket.
- Preserve existing research artifacts, audit findings, and candidate/decision
  records unchanged. This inventory does not invalidate, rewrite, or requalify
  those records.
- Do not choose the future research decision procedure, candidate policy, or
  research window. The user will choose the new research decision process after
  integration and review of this inventory/repair plan.

## Acceptance criteria

- [x] A metadata-only service/API returns per-symbol available duration and
      coverage, admitted bytes, separate pending estimates, gap/quality state,
      and strict replay readiness with exact blockers.
- [x] Source, dataset, manifest, partition, and snapshot provenance are explicit
      and deterministically bound; stale/conflicting metadata fails closed.
- [x] Descriptive availability and strict replay readiness remain independent,
      and a blocked symbol does not incorrectly block clean symbols.
- [x] A deterministic repair plan identifies affected partitions and operations;
      an explicit stale-plan-checked action dispatches selected symbols through
      the existing durable synchronization path without deleting valid data.
- [x] Behavior tests use metadata fixtures with materially different coverage,
      admitted bytes, pending estimates, gaps, verification states, and source
      identities; assert that inventory/readiness/repair plans change correctly.
- [x] A guard test proves the inventory does not call candle/trade value
      loaders, read market-value columns, or launch a research job.
- [x] Existing historical research records remain byte-for-byte untouched, and
      no research restart or decision-process selection is performed.

## Non-goals

- No market-value inspection, backtest, replay, candidate selection, promotion,
  holdout evaluation, or profitability claim.
- No archive deletion or rewriting of valid admitted partitions.
- No automatic repair execution or research restart; repair requires an explicit
  operator action, and research remains outside this ticket.
- No new research decision process; that choice belongs to the user after
  integration and inventory review.

## Verification

Run the focused backend metadata-inventory and archive-readiness behavior tests
only. Verify the guard test and inspect the resulting diff for changes outside
the new inventory contract/tests and this ticket/map.

## Progress (2026-12-03)

The initial backend slice added metadata inventory and advisory plans. The
current implementation adds on-disk manifest/checksum verification, strict
readiness blockers for invalid/missing local evidence, safe per-symbol repair
planning, and an explicit inventory-identity-checked action that dispatches to
the existing durable archive-sync job path. The focused inventory test module
passes 8/8 using fixtures. A missing official monthly checksum now falls back
to separately checksummed official daily objects; when those are unavailable,
the partition remains pending. Three focused source-planning tests pass.

A real PEPEEUR repair job completed on 2026-12-03 through an isolated maintenance
job database and refreshed the production archive index at
2026-12-03T19:01:01.897801+00:00. Six partitions were processed. A subsequent
inventory verified active local manifests and partition checksums for all ten
symbols and reported no local disk-verification failures. It still reports 41
pending partitions, and 88 per-symbol repair items: 41 acquisition items and
47 metadata/source-quality reconciliation items. PEPEEUR has no planned repair
items but remains partial for strict replay; the other symbols also remain
partial or blocked. These findings do not establish archive-wide strict replay
readiness. No research or holdout data was read.

## Answer

Resolved the inventory and controlled repair workflow. The inventory API binds
per-symbol coverage, exact local checksum evidence, quality findings, estimates,
and strict replay blockers to a snapshot identity. The repair API rejects stale
plans and submits a selected symbol to the existing durable synchronizer. The
production PEPEEUR job completed, and the dated ten-symbol snapshot is recorded
in `analysis-reports/production-archive-readiness-2026-12-03.md`. Remaining
archive findings are explicit operational work, not hidden by this ticket's
resolution. Focused inventory tests passed 8/8; three official-source fallback
tests passed; both generated TypeScript contracts passed their checks.

## Data preparation follow-up (2026-12-03)

The operator then ran bounded durable synchronization jobs for the remaining
symbols and a final all-symbol refresh. The index at
`2026-12-03T20:45:54.176538+00:00` reports zero pending partitions and current
metadata. All ten symbols reach 2026-12-03 UTC. Every active local manifest and
partition checksum verifies; one-day strict replay snapshots succeeded for all
ten symbols with 1,440 candles each.

The inventory now distinguishes 89 known official source-quality gaps from
executable repairs. Its repair action refuses to dispatch a review-only item.
The source-quality findings remain blocked over their affected older spans.
Checksum-verified official daily files at all eight distinct malformed
timestamps reproduce a truncated or missing row; a full BTCEUR March 2023
daily replacement reproduced the monthly source's 81 gaps and one invalid row
and was not promoted. No candle was invented or quality gate weakened. PEPEEUR's
one continuous range is now correctly marked ready despite its intraday first
listing date. The exact available ranges and per-symbol state are in the dated
report. The focused inventory tests pass 10/10; the historical source-planning
tests still pass. No research or historical evidence was changed.
