# 182 — Export verified replay bundles for local use

**Type:** evidence / export

**Blocked by:** 29, 180 local milestone

**Status:** claimed

**Local milestone:** resolved for 183. Azure acceptance remains open.

The owner approved a local engineering milestone separate from pilot
acceptance. All Azure checks below remain mandatory.

## Objective and acceptance

Package the Ticket 180 event streams and matching journal snapshots for verified incremental download. Reuse Ticket 29 retention and catalogue semantics and existing checkpoint and report utilities. Local validation must work offline before Azure provisioning.

- [ ] Seal bounded, compressed, immutable segments with experiment/run and generation IDs, schema and build, sequence and time bounds, counts, checksums, predecessor links, explicit gaps, initial snapshots and terminal journal watermarks. Rotate without splitting a transaction or losing reconstruction context.
- [ ] Implement resumable publication through a storage interface and local download with least privilege. Verify each segment before marking it durable. Retry interruptions idempotently and preserve unverified local evidence. Apply a measured storage budget and surface exhaustion before data loss.
- [ ] Provide a credential-free offline validator that decodes the bundle, verifies event ordering, restores initial state, checks depth and trade continuity, joins order lifecycles to outcomes and reconciles counts and balances with source journals. Report usable intervals and precise exclusions by symbol. Respect identical timestamps and legitimate no-trade periods.
- [ ] Round-trip a multi-symbol fixture including restarts and inspect known values. Reject missing, corrupt, duplicated, reordered, wrong-origin and wrong-generation segments. Verify downloads exclude secrets. Deliver a documented local inspection command. Executing the Paper simulator on the bundle is deferred.

## Implementation record

### Azure pilot retention and verification

- [ ] Publish the losslessly compressed Ticket 180 hourly segments and required replay snapshots, journal records and manifests to private Azure Blob Hot storage with 30-day rolling retention from successful publication. Apply expiry to sealed, verified bundles with all dependencies covered. Preserve required opening state and shared payload objects through the latest dependent segment's expiry. Respect protected holds. Retain the local copy until the remote object and manifest have passed verification.
- [ ] Verify checksums for both compressed bytes and the decompressed content, event counts, sequence and generation continuity, and references on download. Prove compression and any deduplication reconstruct exact replay inputs across hourly boundaries. Exercise missing and corrupt payloads, interrupted uploads and expiry with shared dependencies.
- [ ] During the Azure pilot, report Paper and Testnet separately by symbol and hour. Measure raw and compressed bytes, retained Hot bytes, journal and snapshot overhead, backups, temporary staging, write and read operations, and replay download volume. Project 30-day storage and costs from that evidence, preserving gap and downtime coverage so quiet or failed captures do not understate the budget.

Append the tested revision, commands, observed results, limitations and evidence links before resolution. See the [implementation order](../map.md#concurrent-azure-engineering-paper-and-testnet-collection).

## Answer — local engineering handoff

On the 21131bdc baseline the [offline CLI](../../../docs/replay-bundles.md)
assembled the fcc58c25 WSL Paper run, published it locally and downloaded
5,523,357 bytes under a 32 MiB budget. Inspection recovered 500 USDT,
10 BTC and 30 ETH ingress records, one ETH order and zero fills. The ETH
quiet interval remains excluded. The verified bundle digest was
`sha256:16172ef3ba9f851e4d81eb8da2f4d93efd409a6ce51d83213978d75156803cb6`.
All five earlier Paper databases also exported 75 USDT per grid with
three posting batches each. These short runs establish no hosting budget.

Ticket 182 pytest modules passed 17 cases with one Windows symlink skip.
WSL rejected a linked member. A subsequent recorded two-grid Testnet
partial fill exposed incorrect order-state inference. After joining the
canonical allocation and order owner, the focused bundle, outcome and
Ticket 169 grid-and-account-stop rerun passed seven cases. Testnet used
fixtures. Missing terminal financial evidence remains incomplete. The
offline verifier relies on an independently pinned digest for provenance.
It does not replay the simulator. No remote publication, expiry enforcement,
Azure coverage, spending or capacity qualification is claimed.
