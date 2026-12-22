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

The next checkpoint added versioned payload wrappers for market, safety,
canonical and runtime ingress, controls, journal decisions, dispatch and
Testnet execution evidence. Four focused tests cover identity, ordering,
the real public normalizer and the private execution parser. Read-only
checks matched 100 recorded Paper canonical ingress events and one recorded
Testnet settlement input to their runtime representations. Verification
of each payload family against complete paired captures remains open.

### Recorded runtime verification

Read the saved Paper shakedown SQLite journals in immutable read-only mode.
All 13,289 ingress records decoded with the runtime ingress decoder and
matched the original stored JSON after passing through the replay codec.
This included 13,137 market events, 88 safety-source inputs, 26 adaptation
observations, 24 allocation commitments and 14 command acknowledgements.
Independently decoded replay envelopes for 6,344 reconciled aggregate
observations, 44 clock responses, 44 venue-rule responses and 14 dispatch
outcomes. Reconstructed 18 operator requests from the durable operator
command table and verified nonce and expiry preservation. The saved Testnet
campaign contributed one settlement input verified through its runtime codec.

The Testnet event log stores lifecycle summaries. Its stream candle entries
lack the underlying frames, and its generation and incident entries lack
the full typed connector record. The saved evidence therefore cannot
verify exact public wire, depth snapshot, derived BBO or generation and
incident payloads across both origins. The inspected Paper journals also
provided zero transition-bearing rows with an empty changed-command list
for direct reconstruction of decision journal entries. Keep the final
completeness criterion open until those producer records are available and
verified. A summary or missing frame cannot substitute for the original
replay input.

Append the tested revision, commands, observed results, limitations and evidence links before resolution. See the [implementation order](../map.md#concurrent-azure-engineering-paper-and-testnet-collection).
