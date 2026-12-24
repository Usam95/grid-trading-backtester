# 183 — Rehearse concurrent Paper and Testnet campaigns on Linux

**Type:** Linux / integration

**Blocked by:** 110, 164, 181, 182 local milestone

**Status:** claimed

## Objective and acceptance

Compose both Linux services with the recorder, export worker and independent monitoring on a disposable local host. Establish a reproducible workload and a measured capacity baseline before cloud deployment.

### Required release and CLI checks

The pilot uses headless services. Ticket 109 owns the optional Studio interface. Ticket 183 owns the combined operator-control proof. A failed or missing check blocks 111 G.

- [ ] Bind both immutable bundles and capture/export tooling to reviewed source, locked dependencies, target, configuration, schemas, scans and test evidence. Verify hashes before offline install. Prove a tampered bundle and incompatible state fail closed. Rehearse side-by-side installation, verified backup, compatible rollback and frozen restore. Require a separate migration review before changing any existing durable schema.
- [ ] Demonstrate the full operator workflow for each runtime from a restricted, authenticated operator account. Bind audited identity to OS credentials and authorized command scope. Reject caller-supplied identity alone, direct database edits and unauthorized users. Exercise status, health, feed age, recording gaps, preview, digest-bound explicit START, pause, grid and account STOP and global emergency stop. Require durable acknowledgement, reason, expiry and replay protection for applicable commands.
- [ ] Test wrong environment, grid, run, expired or reused preview, concurrent STOP and disconnected operator. Verify independent alert delivery, STOP access after reconnect, terminal reconciliation and frozen restart. Record individual outcomes for each runtime if global STOP only partially succeeds. Rehearse with recorded transports and no live credentials.

### Concurrent workload

- [ ] Package exact releases for both services. Isolate OS users, state directories, SQLite writers, locks, logs, network permissions, resource limits, credentials and STOP scopes. Prove Paper and recorder processes cannot obtain Testnet credentials through files, environment or VM identity. Verify independent manual activation, global emergency stop and frozen reboot.
- [ ] Support explicitly bounded, renewable-by-new-approval campaign windows in both environments. Respect existing Testnet predecessor, account custody, restart and order-limit rules. Prove duration and combined request budgets are enforceable with recorded transports, including a rejected oversize configuration.
- [ ] Measure Paper alone, Testnet alone and overlap at one, two and five paired symbols. Include coincident closes, fill bursts, slow storage, export outage, backup, compaction, process kill and restart. Record CPU, memory, disk growth, throughput, queue lag, trade age at commit, coverage and recovery time. Verify non-blocking backup cadence left open in Ticket 30.
- [ ] Verify checksummed local downloads from both services with Ticket 182 and compare them to the journals. Publish measured sizing, resource limits, failure thresholds, rollback and restart instructions. Label injected evidence and keep real exchange access separately authorized.

## Implementation record

### Answer — local rehearsal checkpoint, partial

Verified the bc1cc85a Git archive before and after Linux extraction using
inventory SHA-256 e3ea8955ad2f44f8e081eaa7974162f6834d74b92bb90dbfaa4765f13eb3df61.
The documented locked install omitted websockets. Added the runtime dependency,
updated the lock and verified a second offline sync in a new environment with
uv 0.11.16, CPython 3.12.13 and websockets 16.1.1. The Testnet application,
sync WebSocket client and replay commands imported. This was an amended
staging tree. The final release needs its own inventory and advisory scan.

Non-root Ubuntu WSL ran rehearse.py. Restart readiness now checks the
listener instead of a stale socket path. WAL, locking, killed writer, disk
full, backup, restore, observer restart and stand-in SIGTERM checks passed.
Paper service, CLI, inventory and release pytest modules passed 21 tests
and six subtests. Network-isolated combined control, budget, 182 and 169
checks passed. The initial recorder test failed at a barrier. After separating
the start and close barriers both recorder tests passed on Linux.

Ran recorded_matrix.py on the staged fcc58c25 Paper release with
--rows 500 --burst 25 --slow-ms 2. Synthetic workers share a process.
The RSS column is the process high-water mark so far. Maximum age is
synthetic creation to commit. This exercise cannot size a VM.

| Paper | Testnet | Rows | Wall s | CPU s | RSS KiB | Disk bytes | Max age ms | Recovery ms |
|---:|---:|---:|---:|---:|---:|---:|---:|---:|
|1|0|500|1.313|0.076|23048|393030|75.974|2.677|
|0|1|500|1.310|0.074|25300|368288|76.390|2.301|
|1|1|1000|1.382|0.122|29068|538282|125.357|3.252|
|2|0|1000|1.337|0.115|29516|736575|80.447|3.829|
|0|2|1000|1.324|0.104|31036|736632|79.820|3.620|
|2|2|2000|1.424|0.230|34948|1010630|82.678|8.177|
|5|0|2500|1.355|0.259|36204|1717934|82.223|6.195|
|0|5|2500|1.500|0.280|36624|1726164|214.650|7.780|
|5|5|5000|1.918|0.578|38984|2708030|250.294|16.800|

The global STOP coordinator uses injected callbacks. The budget guard
requires explicit measured capacity. Neither is yet a deployed control.
Independent OS identities, credentials, cgroups, real service overlap,
alert delivery, reboot and combined operator proof remain open. No signed
requests, Azure changes or spending occurred.

Append the tested revision, commands, observed results, limitations and evidence links before resolution. See the [implementation order](../map.md#concurrent-azure-engineering-paper-and-testnet-collection).
