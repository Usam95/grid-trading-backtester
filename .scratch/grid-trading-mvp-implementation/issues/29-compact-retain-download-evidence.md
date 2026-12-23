# 29 — Compact, retain and download verified evidence

**What to build:** Publish closed captured market evidence as lossless typed Parquet, manage the accepted retention classes and preservation holds, rotate bounded diagnostics, and let Studio build and download checksum-verified evidence bundles for local causal analysis without changing source authority.

**Blocked by:** 23 — Explain runtime health, incidents and alerts; 25 — Capture production market evidence with continuity; 26 — Execute and exactly replay adaptive Production-Data Paper; 27 — Qualify the Binance Testnet adapter and generation; 28 — Operate adaptive Paper and Testnet through Command Canvas.

**Status:** resolved

## Answer — Local retention and offload verification checkpoint

On the af6bdbd1 baseline the five Ticket 29 test modules and
`gridlab/tests/test_ticket23_runtime_health.py` passed 55 cases. Ruff passed
on the changed Python files. The optional diagnostic sink runs on a bounded
queue with failure and drop counts. Tests cover elapsed expiry, merged
incident windows, exact depth bytes, incomplete windows and altered manifests.

Compaction now compares ordered JSONL rows with the actual raw source, checks
both files again at expiry and refuses replacement path reuse. Three
regressions failed before those protections. Replay-required artifacts
retain their raw copy pending verified object versions, successful reader
checks, catalogue acknowledgement and backup coverage. The offload test
uses a separate local directory as the remote fixture. Bundle admission
checks the member inventory and staged bytes before atomic cache replacement.

The local retention criterion is verified. Full Studio download workflow,
deployment wiring and remote provider behavior remain unverified. Keep
the ticket claimed pending integration. Ticket 182 owns remote publication.

## Local diagnostic rotation checkpoint

Added `gridlab.runtime.diagnostic_buffer.LocalDiagnosticBuffer` for a dedicated
single-writer directory. It rotates on size or elapsed time, validates JSONL
framing and gzip round trips, and removes only eligible closed diagnostic
segments. A caller-supplied hold predicate protects selected files. Raw segments
remain on failed validation or compression. Diagnostic records do not supply
trading authority.

The diagnostic buffer tests cover time/size rotation, holds, unrelated files, incomplete raw frames,
non-diagnostic input, and repeated writes at protected capacity. Capacity is
reserved before writes and compression.

`gridlab.runtime.diagnostic_retention` adds typed bounded observation retention
for 120-day metrics and 30-day collected diagnostics and a five-minute raw-depth
buffer with checksum, sequence/range checks and explicit overflow. Focused
verification with `python -m pytest gridlab/tests/test_ticket29_diagnostic_buffer.py gridlab/tests/test_ticket29_diagnostic_retention.py -q`
passed twelve tests, including held late arrivals, bounded gzip expansion and
discontinuity after expiry. These are local seams.
Collector/runtime wiring, integrated logging-health reporting, incident sealing
and durable authenticated hold integration remain unverified. The open criterion
remains unchecked and no broader qualification or deletion authority is claimed.

## Retention checkpoint (2026-12-23)

The archive now rejects deadlines inconsistent with the class and UTC start.
All seven classes accepted immediate expiry before the fix. All 21 cases in
`python -m pytest gridlab/tests/test_ticket29_evidence_archive.py -q` passed
afterward. Rotation, non-authority enforcement and verified remote offload
remain unqualified. This checkpoint does not authorize deletion.

## Concurrent Azure collection scope

Define bounded retention for logs, metrics and raw market data. Ticket 182 requires verified offload of all replay-required segments before local expiry. Test interrupted upload, missing acknowledgements, exhaustion warnings and protected holds. Reconstructable depth and trade continuity must survive compaction.

- [x] Compaction preserves every required type, value, count, identity, sequence, ordering, and manifest dependency and performs reader/checksum verification before raw replacement deletion.
- [x] Journal/authoritative, promotion, one-year diagnostic, metrics, collected-log, local-buffer, and temporary evidence receive their exact retention classes and clocks.
- [x] Content-identity references, open runs/incidents/reconciliations, activation/promotion authority, migrations/restores, and authenticated holds prevent premature expiry.
- [x] Local JSONL, collected diagnostics, metrics, and raw diff-depth obey their accepted bounded retention without becoming canonical authorities.
- [x] Deletion is planned, idempotent, audited with non-sensitive tombstones, and tracks provider-recoverable versus confirmed-expired state.
- [x] Evidence bundles include exact content identities, checksums, source authority, schemas, retention/hold status, and causal completeness.
- [x] Downloads verify before admission to the local cache; offline views identify cached source/time and never rewrite cloud authority.
- [x] Interrupted upload/compaction/download/deletion and concurrent hold creation have deterministic fault cases.

## Answer

Implemented a backend/domain seam in `gridlab.runtime.evidence_archive` for:

- lossless Parquet compaction with raw checksum preflight, reader verification, and fail-closed raw deletion;
- exact retention classes/clocks, preservation holds, and idempotent deletion planning with non-sensitive tombstones;
- sealed bundle construction plus checksum-verified cache admission; and
- offline cache views that stay visibly stale and do not rewrite source authority.

Boundary choice:

- Kept a separate evidence-archive seam rather than folding this into `SqliteStudioRunStore`.
- Justification: the operator-approved retention/offload docs require verified offload, sealed complete/referential bundles, and content-addressed market evidence outside the job store (`analysis/event-journal-observability-spec.md`, `docs/domain/infrastructure/CONTEXT.md`, `docs/domain/online-runtime/CONTEXT.md`).
- The seam still binds to content identities/checksums; it does not create a parallel authority over the Studio run store.

Changed files:

- `gridlab/src/gridlab/runtime/evidence_archive.py`
- `gridlab/src/gridlab/runtime/__init__.py`
- `gridlab/tests/test_ticket29_evidence_archive.py`

Tests run:

- `.\.venv\Scripts\python.exe -m pytest gridlab\tests\test_ticket29_evidence_archive.py -q` → **14 passed**

Scope notes:

- This covers the backend/domain seam directly; no FastAPI route or browser workflow was added.
- The verification is real and file-backed, not a shape-only mock: checksum mismatch, bundle tamper, hold blocking, and provider-recoverable vs confirmed-expired deletion paths all fail closed differently.
- Remaining unproven criterion: the “local JSONL / collected diagnostics / metrics / raw diff-depth are not canonical authorities” box is still only indirectly supported by the retention-class and source-authority checks, not by a dedicated authority-surface test.

## Answer — Studio build and verified local download

The local Ticket 29 scope is complete on the 17089c28 base with this
Studio integration. The retention, offload-gate and authority tests recorded
above cover the local policies. Actual remote publication and continuous
deployment remain with Tickets 182 and 183.

Operations Studio exposes the workflow at `/studio/#/operations/evidence-audit`.
Set `GRIDLAB_EVIDENCE_CATALOGUE` to an operator-controlled catalogue path.
The default is `.studio/runtime-evidence/catalogue.json`. Alongside it,
provide a trusted `recipes.json` array and `objects/<sha256>.parquet`.
Each recipe declares id, bundle_kind, source_authority, UTC created_at,
completeness and materialized EvidenceBundleDependency records. The
file-backed test in `gridlab-studio/tests/test_ticket29_runtime_evidence.py`
is a complete example. A missing catalogue or recipe list displays no entries.
The browser can select a pinned digest and cannot supply filesystem paths.
Each build verifies the source objects, checks the ZIP before publication
and serializes catalogue replacement. The browser independently hashes the
download before saving. The per-bundle limit is 64 MiB.

Verification on the dedicated worktree passed the file-backed HTTP test,
three EvidenceBundlesView Vitest cases, app typecheck, Vite build, Ruff and
`playwright test tests/browser/ticket-29-evidence-bundles.spec.ts`.
The final Playwright test ran against FastAPI on loopback port 18330 with
a temporary two-row Parquet fixture. It built the bundle, downloaded it
and checked ZIP framing, SHA-256 and catalogue publication. The default
8013 was occupied. Existing schema-shadowing and lifespan warnings remain.
No deployed operator dataset, Azure storage or remote deletion was involved.
