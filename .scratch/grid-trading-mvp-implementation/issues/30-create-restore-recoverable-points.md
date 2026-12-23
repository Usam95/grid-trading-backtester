# 30 — Create and restore verified recoverable points

**What to build:** Protect the complete online durable state with transactionally consistent, content-verified off-node recoverable points and a deterministic restore path that selects a compatible point, replays the journal tail, verifies invariants, reconciles external facts, and finishes operator-accessible and frozen.

**Blocked by:** 24 — Reconcile ambiguity and restart frozen; 29 — Compact, retain and download verified evidence.

**Status:** resolved

## Concurrent Azure collection scope

The recorded resolution leaves the non-blocking backup cadence criterion unchecked. Ticket 183 measures that behavior for both journals under load and 184 verifies off-host restore, fencing and frozen recovery. Preserve the original resolution and its scope.

- [ ] A changed authoritative state triggers complete online backup at the accepted nominal cadence without blocking safety-critical processing.
- [x] Only a complete uploaded, checksum-verified, reader-verified, catalogued package with exact schema/release/dependency identities counts as a recoverable point.
- [x] Protected-position lag is measured against committed application history and raises the accepted protection failure before exceeding the 15-minute RPO.
- [x] Daily, pre-change, post-change, fallback, reference, expiry, and preservation rules retain the accepted point set.
- [x] Restore rejects partial, corrupt, incompatible, or unverified points and can fall back without overwriting failed evidence.
- [x] Newest and older-point restores rebuild projections, replay the tail, pass invariants, admit late evidence, reconcile, and finish `FROZEN_READY` without rolling the venue back.
- [x] Weekly isolated restore and full-disaster drill entry points produce content-identified reports and measure the 60-minute frozen RTO boundary.
- [x] Credential isolation, unavailable read-only venue evidence, and late-fill-during-outage cases are tested.

## Answer

Implemented `gridlab.runtime.recoverable_points` as the backend/domain recovery seam:

- transactionally consistent SQLite online backup capture/publish;
- fail-closed admission for partial/corrupt/incompatible/unverified points;
- protected-position lag measurement against committed history and cadence-based backup triggering;
- retention/hold evaluation for daily, pre-change, post-change, fallback, reference, expiry, and preservation cases; and
- restore/drill flows that rebuild the runtime, replay the journal tail, admit late evidence, and produce content-identified reports.

Investigation result:

- The default restore path returning `PENDING_EVIDENCE` was a correct fail-closed outcome, not a replay/rebuild gap. The runtime finished `FROZEN_READY`; the reconciliation seam still saw unresolved venue evidence in this test setup.
- To prove the central restore criterion, the strengthened tests exercised the reconcile seam explicitly and separately proved the fail-closed branch when evidence was genuinely missing.

Boundary reuse:

- Reused Ticket 29’s content-identity/checksum/verify-before-admit pattern by making publish/restore gate on file checksum plus reader verification before a point counts as recoverable.
- Reused Ticket 29’s preservation-hold seam via `EvidenceHold` for retention; no parallel evidence authority was created.
- Reused `DomainTime`/content-identity semantics instead of inventing new recovery identifiers.

Changed files:

- `gridlab/src/gridlab/runtime/recoverable_points.py`
- `gridlab/src/gridlab/runtime/__init__.py`
- `gridlab/tests/test_ticket30_recoverable_points.py`

Tests:

- `.\.venv\Scripts\python.exe -m pytest gridlab\tests\test_ticket30_recoverable_points.py -q` → `11 passed`

Scope notes:

- Real backend/domain seam: yes.
- Protocol-only seam: no.
- Follow-on not proven here: the direct non-blocking safety-critical-processing claim remains unchecked by design.
