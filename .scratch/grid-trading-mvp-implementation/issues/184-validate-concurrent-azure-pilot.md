# 184 — Validate concurrent multi-symbol operation on Azure

**Type:** Azure / capacity

**Blocked by:** 33 pilot, 34 pilot, 111 G, 183

**Status:** open

## Objective and acceptance

Run an engineering pilot on the approved Azure deployment. Bind the release, VM, budgets and workload to the Ticket 111 preview. Coordinate with Ticket 35 to reuse measurements while retaining its separate formal workload and verdict.

- [ ] Check the signed-off pilot evidence in 33 and 34 and the applicable 111 H approval. Re-test 183's authenticated CLI and independent alerts on the deployed host, including loss of SSH, recovery access, scoped STOP and rejection of unauthorized commands. Require this proof before enabling an order campaign. Keep Studio integration optional.

- [ ] Verify actual disk mounts, process and identity isolation, Testnet-only secret retrieval, egress, storage permissions, independent heartbeat alerts, remote STOP and frozen restore from private Blob. Prove prior writers are fenced and reconcile Testnet custody before any new START.
- [ ] Record separate baselines, then stage simultaneous operation for one paired symbol for one hour, two for six hours and five for 24 hours. Predeclare equivalent configurations, explicit Testnet campaign approvals, time budgets, safety and coverage criteria. Advance only after clean reconciliation and verified local downloads. Record downtime and pauses separately.
- [ ] Stress backup, export, storage outage, reconnect and restart. Measure CPU credits, memory and disk headroom, processing latency, per-symbol gaps, REST weights, cost including retained bytes, and time to recover. Apply the approved capacity and cost thresholds. Require resize and retest or an inconclusive verdict if evidence is inadequate.
- [ ] Demonstrate the local validator on independently downloaded production and Testnet segments for the same window. Require both origins, all declared grids, continuous verified intervals, matching dispatch/settlement totals, and explicit exclusions. Record a scoped pilot decision and supported concurrency. No automatic progression to a longer run.

## Implementation record

Append the tested revision, commands, observed results, limitations and evidence links before resolution. See the [implementation order](../map.md#concurrent-azure-engineering-paper-and-testnet-collection).
