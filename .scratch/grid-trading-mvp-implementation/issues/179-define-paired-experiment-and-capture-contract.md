# 179 — Define paired experiments and the replay input contract

**Type:** experiment design / evidence

**Blocked by:** None

**Status:** resolved

## Objective and acceptance

Define the versioned experiment manifest and the complete ordered inputs needed to reproduce decisions and simulate fills later. Cover one active grid per symbol, several symbols per environment, and separate account generations. Production trading and replay implementation stay outside this milestone.

- [x] Bind a shared experiment ID to distinct run, grid, account-generation and grid plan epoch IDs, exact build and dependency hashes, policy versions, symbol mappings, time window, UTC clock sources and uncertainty. Pin starting base holdings, quote holdings, grid allocation, reservations, open orders, inventory lots, fees, venue filters, precision, strategy inputs, execution assumptions and random seeds where used.
- [x] Define required event types and codecs per source, including raw public payloads and provenance, source sequence, exchange/receipt times, monotonic offsets, durable processing order, timer expiries, decision and control inputs, and gap boundaries. Define the minimum warmup history, book snapshot bridge and initial state at each independently usable segment.
- [x] Declare production and Testnet origins separately. Record every difference in configuration, costs, rules or opening inventory and mark which comparisons are valid. Keep actual Testnet executions as reference outcomes for a later simulation. Label all engineering data non-qualifying.
- [x] Prove deterministic manifest identity, schema compatibility and rejection of conflicting symbol, generation, missing initial state and reordered input fixtures. Document the mapping from every input consumed by current strategy, safety and fill code to a stored field. Include an explicit completeness matrix for replaying recorded orders versus regenerating strategy decisions.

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

## Answer

The v1 manifest and capture contract are implemented with versioned codecs
and tested against recorded runtime inputs. Nested ingress inside decision
journal records now uses the runtime ingress codec, preserving receipt time
and the full persisted document.

- A bounded, read-only capture used both live public connectors with no
  exchange credentials. Production emitted 2,309 market frames, 273 derived
  quotes, 103 reconciled aggregate observations, four incidents, one depth
  snapshot and both generation boundaries. Testnet emitted 12 market frames,
  six derived quotes, two incidents, one depth snapshot and both boundaries.
  Every record survived a JSON round trip and every public frame matched its
  embedded source digest. Testnet emitted no reconciled aggregate records
  before its stale-feed stop. That capability is still unproven for a
  complete paired capture under Ticket 180.
- The raw evidence stays in this worktree under
  `.scratch/ticket179-production_public-190855.jsonl` (SHA-256
  `65ad9d8e73509616f3fdfc3ed50a5ecd4427f82a58d5aeb8c6ee8fea4287efd0`) and
  `.scratch/ticket179-testnet-190855.jsonl` (SHA-256
  `867fbecc2998d2eaa860ac29fd2d1e7f59a75fbd74a0f2e6766403716e82e5ef`).
- The previous query compared a JSON object with an array. Reading the
  object's `command_ids` field located transition records with no changed
  commands. From Paper journals `6b1492ad0c6d8b9f`, `9a9d2a658693146c`
  and `68220552392624d9`, 180 decision records preserved their full ingress,
  transition JSON and both journal and transition fingerprints. The sample
  covered 174 market observations, three retained adaptation observations
  and three initial risk baselines. It did not cover a live grid replacement
  or transitions with changed commands.

Verification used `pytest -o addopts='' -q
gridlab/tests/test_ticket179_paired_experiment.py`, Ruff on the changed
codec and `git diff --check`. The [implementation order](../map.md#concurrent-azure-engineering-paper-and-testnet-collection)
assigns full paired capture, completeness measurement and gap handling to
180 and 182. The short verification captures carry no qualification credit.
