# 29 — Compact, retain and download verified evidence

**What to build:** Publish closed captured market evidence as lossless typed Parquet, manage the accepted retention classes and preservation holds, rotate bounded diagnostics, and let Studio build and download checksum-verified evidence bundles for local causal analysis without changing source authority.

**Blocked by:** 23 — Explain runtime health, incidents and alerts; 25 — Capture production market evidence with continuity; 26 — Execute and exactly replay adaptive Production-Data Paper; 27 — Qualify the Binance Testnet adapter and generation; 28 — Operate adaptive Paper and Testnet through Command Canvas.

**Status:** claimed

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
- [ ] Local JSONL, collected diagnostics, metrics, and raw diff-depth obey their accepted bounded retention without becoming canonical authorities.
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
