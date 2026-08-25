# 25 — Capture production market evidence with continuity

**What to build:** Normalize and durably capture production public trades, best bid/offer, and targeted depth for one active symbol with explicit stream generations, rotation, ordering, gaps, snapshot bridges, bounded buffers, and replayable source identities.

**Blocked by:** 03 — Prove the manifested production-data tracer bullet; 05 — Persist and exactly replay one adaptive decision path; 21 — Run one mode-isolated adaptive runtime against a fake venue; 23 — Explain runtime health, incidents and alerts.

**Status:** resolved

- [x] Production public streams normalize into the same canonical market-event contracts used by historical replay.
- [x] Each connection generation records endpoint, subscriptions, source identities, continuity result, link to its predecessor, and closure reason.
- [x] Finite-stream rotation overlaps before the accepted deadline and proves continuity before retiring the predecessor.
- [x] Duplicate, out-of-order, missing, stale, overflowed, or contradictory evidence creates an explicit gap/anomaly and cannot be silently dropped or reordered.
- [x] Depth uses a proven snapshot/diff bridge; missing or inconsistent depth downgrades/fails according to the accepted decision policy.
- [x] Every observed trade and BBO for the active symbol is retained; decision-relevant depth is retained and raw diff depth stays in the bounded incident ring.
- [x] Capture load, queue age, disk growth, and fidelity remain observable and bounded under representative bursts.

## Answer

Implemented an additive `gridlab.runtime.market_data` module for injectable public-market-data capture and normalization without any live Binance socket wiring. The module normalizes raw public trade/BBO/depth observations into the existing canonical event contracts, records per-generation endpoint/subscription/source-identity/continuity metadata, detects ordering and depth anomalies (out-of-order, contradictory depth), and retains trade/BBO/depth evidence with a bounded incident ring.

**Rotation and continuity (added in the second commit `8b6d96d`).** `MarketDataCaptureEngine.rotate(...)` starts a successor generation before an `accepted_deadline`; if the deadline is already missed it fails closed (`DepthDecision.FAIL`, `CaptureQuality.FAILED`, a `ROTATION_DEADLINE_MISSED` incident) rather than silently rotating. Otherwise it captures through the successor source and only marks the predecessor generation `closure_reason="ROTATED"`/`ended_at=<rotation time>` (retiring it) once `_proves_continuity(...)` confirms the successor's first retained sequence picks up at or before the predecessor's last one with no gap; if continuity cannot be proven, the predecessor is kept alive and a `ROTATION_CONTINUITY_FAILED` incident is raised instead.

**Snapshot/diff depth bridge.** `MarketCapturePolicy.depth_required` declares the accepted decision policy for the active symbol. Each depth diff is checked against the running snapshot `update_id` using standard snapshot-bridge semantics (`first_update_id <= snapshot_update_id + 1 <= update_id`); a proven bridge yields `DepthDecision.ACCEPT`, a broken bridge raises a `MISSING_DEPTH_BRIDGE` incident and yields `DepthDecision.FAIL` when depth is required for the symbol, or `DepthDecision.DOWNGRADE` when it is not.

**Bounded burst observability.** `MarketDataMetrics` (`queue_age_seconds`, `disk_growth_bytes`, `fidelity_score`) is computed on every capture and `CaptureQuality` reflects anomalies/bridge failures. A dedicated burst test drives duplicate/out-of-order/broken-bridge events through one capture call and asserts the incident ring stays bounded at `max_incidents`, every event is accounted for (`retained + anomalies >= observed`, no event silently dropped), retained event order stays monotonic in `source_sequence`, and the declared policy bounds (`max_queue_age_seconds`, `max_disk_growth_bytes`) are respected.

**Verification (both commits combined, independently re-run by the coordinator):**

```powershell
.\.venv\Scripts\python.exe -m pytest gridlab\tests\test_ticket25_market_data.py gridlab\tests\test_ticket21_online_runtime.py gridlab\tests\test_ticket23_runtime_health.py -q
```

Result: **26 passed** (5 Ticket 25 tests + 21 pre-existing Ticket 21/23 tests -- no regressions).

**Scope confirmed.** No real network connection to Binance was opened at any point; capture is driven entirely through the injectable `MarketDataSource` protocol and a deterministic fake source in tests, mirroring Ticket 21's fake venue adapter pattern. Wiring a live public-data socket to Binance itself remains explicitly out of this ticket's scope.

Commits: `1146b32` (initial normalization/generation/anomaly/retention), `8b6d96d` (rotation+continuity, snapshot/diff bridge, bounded burst metrics -- completes all 7 acceptance criteria).
