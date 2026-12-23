# 182 — Export verified replay bundles for local use

**Type:** evidence / export

**Blocked by:** 29, 180

**Status:** open

## Objective and acceptance

Package the Ticket 180 event streams and matching journal snapshots for verified incremental download. Reuse Ticket 29 retention and catalogue semantics and existing checkpoint and report utilities. Local validation must work offline before Azure provisioning.

- [ ] Seal bounded, compressed, immutable segments with experiment/run and generation IDs, schema and build, sequence and time bounds, counts, checksums, predecessor links, explicit gaps, initial snapshots and terminal journal watermarks. Rotate without splitting a transaction or losing reconstruction context.
- [ ] Implement resumable publication through a storage interface and local download with least privilege. Verify each segment before marking it durable. Retry interruptions idempotently and preserve unverified local evidence. Apply a measured storage budget and surface exhaustion before data loss.
- [ ] Provide a credential-free offline validator that decodes the bundle, verifies event ordering, restores initial state, checks depth and trade continuity, joins order lifecycles to outcomes and reconciles counts and balances with source journals. Report usable intervals and precise exclusions by symbol. Respect identical timestamps and legitimate no-trade periods.
- [ ] Round-trip a multi-symbol fixture including restarts and inspect known values. Reject missing, corrupt, duplicated, reordered, wrong-origin and wrong-generation segments. Verify downloads exclude secrets. Deliver a documented local inspection command. Executing the Paper simulator on the bundle is deferred.

## Implementation record

Append the tested revision, commands, observed results, limitations and evidence links before resolution. See the [implementation order](../map.md#concurrent-azure-engineering-paper-and-testnet-collection).
