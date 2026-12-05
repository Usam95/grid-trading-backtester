# Restore the Ticket 17 regime-cell concentration contract

**Status:** Accepted
**Date:** 2026-12-05
**Decision source:** Ticket 134; validation-and-promotion specification, acceptance 5

## Context

Ticket 17's normative concentration rule limits one regime cell to 70% of the
sum of strictly positive regime-cell net results. The implementation instead
used an undocumented 35% cap on positive symbol and calendar-month shares. Those
are different dimensions and did not measure the approved regime-cell claim.
Ticket 133 now scopes candidate-eligible regime evidence to independently
executed rolling primary test folds and reports realized-only and net
flow-adjusted attribution separately.

## Decision

Compute concentration from each proposed-symbol regime cell's rolling-test
`net_pnl`, in the proposed symbol's quote asset. The share is the largest
strictly positive cell result divided by the sum of all strictly positive cell
results. A share at or below 70% passes; a share above 70% fails. Negative and
zero cells do not reduce the denominator. If the denominator is zero or the
required result evidence is incomplete, report insufficient evidence and do not
pass the gate.

Symbol and calendar-month shares remain visible as diagnostics and do not
control candidate admission. Negative-cell survival, accounting, execution
safety, and all other independent gates remain mandatory and non-compensating.
Realized-only paired-cycle attribution is not a substitute for net cell result.

The gate identity is
`ticket17-positive-regime-cell-net-result-share/v1`. Ticket 17 evidence moves
to schema v3 and panel-job/cache identity changes so evidence produced under the
prior 35% rule cannot satisfy a current candidate decision. Existing v1/v2
artifacts remain historical records and are not rewritten or reinterpreted.

## Consequences

- Candidate decisions require current v3 concentration evidence with the exact
  gate identity, rolling-test scope, declared quote-asset units, positive-result
  denominator, and provenance.
- A zero positive-result denominator is nonpassing insufficient evidence, not a
  successful zero-concentration result.
- Diagnostic symbol/month shares may be reported, but cannot reject or rescue a
  candidate.
- This correction changes evidence semantics; it does not tune thresholds,
  access reserved dates, or establish profitability or promotion readiness.
