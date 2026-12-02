# 108 — Align canonical paired-cycle obligations with venue-accepted rung prices

**Type:** correctness / venue quantization / paired-cycle provenance

**System topic:** One venue-valid grid-price representation shared by strategy
intents, accepted execution orders, and canonical paired-cycle accounting.

**What to build:** Fix the demonstrated gap in which the strategy and canonical
accounting retain an unquantized planned paired rung while accepted orders use
the venue-quantized price. Preserve exact identity and contract checks so the
corrected plan yields computed cycle evidence only when the accepted order
actually matches its paired obligation.

**Blocked by:** None. Ticket 59 remains resolved; the investigation and
three-candle reproduction are persisted in
analysis-reports/ticket-59-follow-up-paired-cycle-provenance.md and
analysis-reports/ticket-59-paired-cycle-price-binding-repro.py.

**Blocks:** Ticket 58 acceptance for paired-cycle evidence.

**Status:** ready-for-agent

## Evidence and source boundary

Two real bounded Ticket 59 Search results had run-level computed provenance
while their paired_cycles sections were unavailable with
accepted_paired_order_contract_mismatch. Exact trial replays isolated
paired_price as the only mismatching field; rung, quantity, and epoch
identities matched. The comparison correctly excluded these results.

Relevant source paths:

- gridlab/src/gridlab/strategy/grid.py:429 attaches planned rung and paired
  prices to grid intents.
- gridlab/src/gridlab/engine/engine.py:315-325 applies enabled venue filters
  to the accepted order.
- gridlab/src/gridlab/execution/exchange_rules.py:49-80 owns the existing
  ExchangeQuantizer.
- gridlab/src/gridlab/engine/projection_accounting.py:123-125 compares the
  accepted order price with the exact canonical paired obligation.
- Ticket 11 plan admission and ExchangeQuantizer are the existing mechanisms
  to inspect and reuse.

The exact comparison is a safety and evidence contract. Do not replace it with
approximate equality, tolerance comparisons, or silent price substitution.

## Required implementation

- Establish one authoritative venue-valid rung representation consumed
  consistently by strategy order intents, execution, and canonical accounting.
- Reuse Ticket 11 plan-admission and ExchangeQuantizer behavior. Do not add a
  second independent price-rounding implementation.
- Preserve exact rung identity, grid-plan epoch identity, paired-obligation
  identity, and accepted order identity through normalization and execution.
- Preserve side-specific venue rounding semantics, Decimal and monetary
  precision, price and quantity filters, minimum-notional requirements, and
  positive grid economics after fees and applicable execution costs.
- Reject normalized plans that collapse distinct rung identities, invalidate
  price ordering, or fail venue/economic constraints. Do not silently remap
  identities after a collapse.
- Preserve the current fail-closed outcome for a deliberately incorrect
  accepted paired price or any other real contract mismatch.
- Keep unavailable cycle evidence distinct from a computed cycle count of zero.

## Acceptance criteria

- [ ] A test-first regression uses the persisted three-candle case and fails
  before the correction with exchange rules enabled.
- [ ] Tick-aligned and tick-unaligned plans are covered, with exchange rules
  both enabled and disabled.
- [ ] The corrected representation is used by strategy intents, accepted
  orders, and canonical paired-cycle obligations.
- [ ] Deliberately incorrect accepted paired prices still make cycle evidence
  unavailable with a specific mismatch reason.
- [ ] Normalization that collapses adjacent rung identities, reverses price
  ordering, or invalidates price/quantity/minimum-notional constraints is
  rejected before execution.
- [ ] The formerly failing three-candle case produces the correct canonical
  completed-cycle count and realized paired-cycle economics.
- [ ] Tests cover native-asset fees, quote-asset accounting, and reconciliation
  between cycle evidence and the canonical fill/order ledger.
- [ ] Reference and compiled execution paths produce equivalent evidence with
  exchange rules enabled.
- [ ] Existing epoch-transition, cancellation, and terminal-disposal behavior
  remains covered and unchanged where the venue-valid plan is already valid.
- [ ] Tests distinguish a computed zero cycle count from unavailable cycle
  evidence.

## Bounded production verification

Run only after implementation tests pass, the implementation commit exists, and
the source tree is clean. The existing Search artifacts were blocked from
Compare both by unavailable paired-cycle evidence and dirty-source provenance.
The verification must address both causes.

- Use the same previously verified pre-holdout production data and effective
  candidate configurations where feasible. The historical Search was BTCEUR
  [2025-06-01, 2025-07-01) with grid.levels 8 and 10; its exact identities and
  result IDs are in the investigation report.
- Do not read, replay, or expose any holdout value. Produce new immutable
  execution and result identities under the corrected clean committed source.
  Leave historical artifacts unchanged.
- Demonstrate computed canonical paired-cycle evidence, clean-source
  provenance, exact result/artifact identities, and truthful Results
  presentation.
- Demonstrate at least one backend-declared compatible comparison group and
  aligned side-by-side presentation in the production browser.
- Demonstrate correct exclusion of intentionally incompatible or unavailable
  evidence. Candidates need not pass profitability or promotion gates.
- If an independent paired-cycle limitation still blocks this workflow, record
  its precise cause and evidence rather than weakening the comparison contract.

## Historical artifact impact

Assess Search, Ticket 17 robustness, candidate, and cached artifacts that may
depend on the prior accounting semantics. Do not assume a historical computed
zero remains valid after this correction. Preserve historical artifacts and
record exact requalification needs. Avoid full-panel reruns unless required to
establish corrected behavior or separately authorized; document any deferred
requalification.

Partial grid fills remain explicitly unsupported by the projection bridge as
partial_grid_fills_are_not_supported. Ticket 08 owns canonical cumulative
partial-fill accounting and Ticket 48 owns the downstream evidence bridge.
Keep a broad partial-fill cycle redesign outside this ticket. Ticket 58 must
show actual partial fills and unavailable paired-cycle evidence without
browser-side reconstruction.

## Non-goals

- Do not weaken exact paired-order contract validation.
- Do not rewrite or mutate historical Search or Ticket 17 artifacts.
- Do not rerun the full five-symbol panel unless a bounded case cannot establish
  the corrected behavior or separate authorization is given.
- Do not evaluate or reveal the locked holdout.
- Do not add Paper, Testnet, live, or other trading authority.

## Branch, commit, and completion

- Integration base: codex/regime-aware-research-studio-migration
- Feature branch: codex/ticket-108-venue-quantized-paired-cycle-binding
- Required commit subject: fix(engine): align paired-cycle prices with venue orders

Resolve this ticket only after the focused engine regressions and the required
clean-source bounded production verification are complete. Record exact
identities, test commands, comparison/browser evidence, historical
requalification findings, warnings, commit SHA, and integration status.
