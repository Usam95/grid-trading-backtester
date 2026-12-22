# 179 — Define paired experiments and the replay input contract

**Type:** experiment design / evidence

**Blocked by:** None

**Status:** claimed

## Objective and acceptance

Define the versioned experiment manifest and the complete ordered inputs needed to reproduce decisions and simulate fills later. Cover one active grid per symbol, several symbols per environment, and separate account generations. Production trading and replay implementation stay outside this milestone.

- [ ] Bind a shared experiment ID to distinct run, grid, account-generation and grid plan epoch IDs, exact build and dependency hashes, policy versions, symbol mappings, time window, UTC clock sources and uncertainty. Pin starting base holdings, quote holdings, grid allocation, reservations, open orders, inventory lots, fees, venue filters, precision, strategy inputs, execution assumptions and random seeds where used.
- [ ] Define required event types and codecs per source, including raw public payloads and provenance, source sequence, exchange/receipt times, monotonic offsets, durable processing order, timer expiries, decision and control inputs, and gap boundaries. Define the minimum warmup history, book snapshot bridge and initial state at each independently usable segment.
- [ ] Declare production and Testnet origins separately. Record every difference in configuration, costs, rules or opening inventory and mark which comparisons are valid. Keep actual Testnet executions as reference outcomes for a later simulation. Label all engineering data non-qualifying.
- [ ] Prove deterministic manifest identity, schema compatibility and rejection of conflicting symbol, generation, missing initial state and reordered input fixtures. Document the mapping from every input consumed by current strategy, safety and fill code to a stored field. Include an explicit completeness matrix for replaying recorded orders versus regenerating strategy decisions.

## Implementation record

The first worktree checkpoint adds the v1 manifest identity, segment
envelope validation and capture field matrix in
`docs/domain/online-runtime/paired-experiment.md`. The focused
`test_ticket179_paired_experiment.py` suite passed all three tests.
Remaining acceptance work includes specifying and validating individual
payload codecs and proving completeness against actual runtime inputs.

Append the tested revision, commands, observed results, limitations and evidence links before resolution. See the [implementation order](../map.md#concurrent-azure-engineering-paper-and-testnet-collection).
