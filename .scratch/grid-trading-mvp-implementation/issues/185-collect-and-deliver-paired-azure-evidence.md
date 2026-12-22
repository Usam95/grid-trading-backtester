# 185 — Collect and deliver paired Azure evidence

**Type:** operations / data collection

**Blocked by:** 184

**Status:** open

## Objective and acceptance

Operate paired campaigns at the accepted Azure capacity. Deliver a locally readable dataset for later replay and a daily account of collection quality.

- [ ] Predeclare symbols, allocation, approved duration, required observations, retention budget and dates. Target a 72-hour observation followed by seven days and then 30 days of collection, subject to acceptance of the preceding window and explicit campaign approvals. Record each bounded run and interruption separately. Never auto-renew Testnet trading.
- [ ] Report daily coverage, quiet periods, event loss, latency, orders, partial fills, cancellations, completed cycles, inventory, fees, incidents, resource consumption and storage cost by environment and grid. Distinguish zero activity from missing evidence.
- [ ] Verify off-host backups and incremental local downloads during collection. Reconcile every terminal journal and preserve the declared opening and closing snapshots. Produce a final paired manifest with per-symbol usable windows, discrepancies, checksums and redaction results.
- [ ] Demonstrate offline decoding and lifecycle inspection on downloaded evidence with network disabled. Report whether the dataset contains sufficient natural executions for each planned comparison. Preserve unfilled and rejected orders. Record shortfalls explicitly and retain data under the approved retention policy. Local simulator execution, comparison UI and formal qualification remain separate work.

## Implementation record

Append the tested revision, commands, observed results, limitations and evidence links before resolution. See the [implementation order](../map.md#concurrent-azure-engineering-paper-and-testnet-collection).
