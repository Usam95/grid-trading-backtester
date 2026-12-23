# 183 — Rehearse concurrent Paper and Testnet campaigns on Linux

**Type:** Linux / integration

**Blocked by:** 110, 164, 181, 182

**Status:** open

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

Append the tested revision, commands, observed results, limitations and evidence links before resolution. See the [implementation order](../map.md#concurrent-azure-engineering-paper-and-testnet-collection).
