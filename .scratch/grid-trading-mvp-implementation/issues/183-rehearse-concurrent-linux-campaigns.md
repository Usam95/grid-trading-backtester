# 183 — Rehearse concurrent Paper and Testnet campaigns on Linux

**Type:** Linux / integration

**Blocked by:** 110, 164, 181, 182 local milestone

**Status:** resolved

**Acceptance boundary:** Bounded Linux rehearsals using recorded transports
only. This resolves the local dependency for 111 G. Cloud installation,
credential custody, deployment capacity and pilot acceptance remain open.

## Objective and acceptance

Compose both Linux services with the recorder, export worker and independent monitoring on a disposable local host. Establish a reproducible workload and a measured capacity baseline before cloud deployment.

### Required release and CLI checks

The pilot uses headless services. Ticket 109 owns the optional Studio interface. Ticket 183 owns the combined operator-control proof. A failed or missing check blocks 111 G.

- [x] Bind both immutable bundles and capture/export tooling to reviewed source, locked dependencies, target, configuration, schemas, scans and test evidence. Verify hashes before offline install. Prove a tampered bundle and incompatible state fail closed. Rehearse side-by-side installation, verified backup, compatible rollback and frozen restore. Require a separate migration review before changing any existing durable schema.
- [x] Demonstrate the full operator workflow for each runtime from a restricted, authenticated operator account. Bind audited identity to OS credentials and authorized command scope. Reject caller-supplied identity alone, direct database edits and unauthorized users. Exercise status, health, feed age, recording gaps, preview, digest-bound explicit START, pause, grid and account STOP and global emergency stop. Require durable acknowledgement, reason, expiry and replay protection for applicable commands.
- [x] Test wrong environment, grid, run, expired or reused preview, concurrent STOP and disconnected operator. Verify independent alert delivery, STOP access after reconnect, terminal reconciliation and frozen restart. Record individual outcomes for each runtime if global STOP only partially succeeds. Rehearse with recorded transports and no live credentials.

### Concurrent workload

- [x] Package exact releases for both services. Isolate OS users, state directories, SQLite writers, locks, logs, network permissions, resource limits, credentials and STOP scopes. Prove Paper and recorder processes cannot obtain Testnet credentials through files, environment or VM identity. Verify independent manual activation, global emergency stop and frozen reboot.
- [x] Support explicitly bounded, renewable-by-new-approval campaign windows in both environments. Respect existing Testnet predecessor, account custody, restart and order-limit rules. Prove duration and combined request budgets are enforceable with recorded transports, including a rejected oversize configuration.
- [x] Measure Paper alone, Testnet alone and overlap at one, two and five paired symbols. Include coincident closes, fill bursts, slow storage, export outage, backup, compaction, process kill and restart. Record CPU, memory, disk growth, throughput, queue lag, trade age at commit, coverage and recovery time. Verify non-blocking backup cadence left open in Ticket 30.
- [x] Verify checksummed local downloads from both services with Ticket 182 and compare them to the journals. Publish measured sizing, resource limits, failure thresholds, rollback and restart instructions. Label injected evidence and keep real exchange access separately authorized.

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

### Answer — isolated recorded Linux rehearsal on 2026-12-24

The [rehearsal record](../../../deploy/native-linux/REHEARSAL.md) includes
the commands, versions, denied access checks, limits, recovery criteria and
12 worker results from nine scenarios. The independent Ubuntu 24.04 WSL
distribution ran with systemd. The distribution restarted frozen. The
shared WSL kernel remained up. No existing distribution was terminated.

The final pair was built from ed0a4ece4906792e68c64deead21a83e2cc1aff4.
The venue-independent gridlab/src tree matched a64109be byte for byte.
SHA-256 identities for the local rehearsal are listed below.

| Artifact | Digest |
|---|---|
| Source inventory | 90046e0b412b6b15ea8ef56cc4779f3ed7f7c77762df5d4b1ef59d32d32a5e93 |
| Source tar | a066eece8da88483357a07a1ebfdb8f823e3c0c3c4ccd8357203cca8a94d761a |
| Paper tar | 2ef32da61ed3911a0b5670a51adf08a000f3696d13835dadebee15c9bf4fbe30 |
| Paper build | 5a1f55eee36f55187164cf6c87178afe3fa98ad457930d7463c1cee069259b4a |

Verified the archive before and after extraction. Both installations used
the locked offline inputs on the disposable host. The side-by-side Paper
install and rollback each recovered all five t181-recovery-five journals
twice at 500 USDT under UID 28183. The earlier t181-opening-five copy
lacked preview.json and was rejected. Incompatible recorded operator state
was refused. No schema migration was attempted. The packaged Linux command
below passed 56 tests and six subtests in a restricted network namespace.

```sh
.checks/bin/python -IB -m pytest -c /dev/null -p no:cacheprovider -q --tb=short \
  deploy/native-linux/test_{combined*,fixture*,host*,recorded_operator,release_inventory,paper_release}.py \
  gridlab/tests/test_testnet_executable_transport_rehearsal.py
```

The packaged host_controls.sh repeat used versioned roots, a private
read-only bind of the new Paper release and fresh state. Both applications
acknowledged 478810d6-9902-444f-a6f3-f689f32b6ed1. The recorded Testnet
campaign used 90 metered fixture calls, reconciled all four fills and stopped
with no authority. The Paper session stopped both grids. The separate
deadline case and the application restore checks passed. Testnet and Paper
replay downloads matched independently checked bundles from stopped fixture
journals. The additional test_fixture_backup.py passed on Linux with source
commits observed during both online backups and restored schema checks.

The limits above apply to bounded offline drills. Request weights were
injected, recorder traffic was synthetic and no exchange connection or
cloud identity was exercised. The source tar needs a verified Linux
dependency cache. Do not copy the disposable UID policy to a cloud host,
enable fixture services there or infer daily growth or host suitability
from this run. A change to a release, target or policy requires rebinding
and verification. Keep every 111 H, 33, 34, 180, 182, 184 and 185 pilot
condition. No Azure resource or authenticated venue order was created.

The supplemental test_fixture_pause.py passed two Linux cases under the
operator UID. Its recorded transport rejected POST before activation, after
scoped pause on BTC, after STOP and on frozen restart. ETH remained separate
and reads and cancellations stayed available. This is a scripted transport
check, not an installed exchange control. The Testnet backup from the new
build also passed identity and integrity verification with both installed
versions. Restore from a private writable copy of the backup set because
the gzip verifier needs temporary space beside the manifest. The original
read-only attempt failed closed. Neither recovery granted authority.
