# 118 — Version research calendar for verified 44-month source

**Type:** research methodology / data-calendar integrity

**Status:** resolved

**Blocked by:** 101, 114, 116 (resolved and integrated).

**Blocks:** New-production-data Ticket 16/17/18/20 evidence and Ticket 60 candidate handoff under the restarted research campaign.

## Decision

Use the nine EUR symbols with continuous verified coverage from 2023-04-01 UTC:
BTCEUR, ETHEUR, SOLEUR, XRPEUR, ADAEUR, BNBEUR, DOGEEUR, XLMEUR, and LTCEUR;
retain the existing five-symbol Ticket 17 research panel and four-symbol
qualification requirement. PEPEEUR lacks this full source window and is outside
this calendar. The 44 complete calendar months are
`[2023-04-01T00:00:00Z, 2026-12-01T00:00:00Z)`.

- Development: 34 months, `[2023-04-01, 2026-02-01)`.
- Initial training: 22 months; four rolling, non-overlapping 3-month test folds.
- Reserved historical holdout: 10 months, `[2026-02-01, 2026-12-01)`.
- Preserve quarterly test-return meaning. Re-express positive-quarter gate
  counts against four tests before seeing new results; preserve economic return,
  cycle, fee, and execution thresholds unless a separately reviewed rationale
  changes them.
- Preserve historical 48/12 artifacts, identities, and reports. The new
  calendar and gate policy have versioned identities so old evidence cannot be
  admitted under the new rule.
- The reserved interval overlaps historically exposed data. Do not claim it
  was never inspected, weaken Ticket 114's exposure gate, execute the holdout,
  or grant qualification authority in this ticket. It may be used for a later
  separately authorized, honestly labeled evaluation.

## Acceptance

- [x] One backend-owned geometry defines the 34/10 source, development, fold,
      and holdout bounds and all consumers use it.
- [x] Ticket 16 walk-forward and Ticket 17 panel gates use four three-month
      folds with 22-month initial training; gate counts are coherent and
      reported with the new method identity.
- [x] Ticket 18, Ticket 20, and Studio validators reject stale 48/12 evidence
      under the new contract while preserving historical records.
- [x] Development consumers cannot read holdout values, and the historical
      exposure gate remains closed for an unseen-holdout claim.
- [x] Specs, backend copy, generated contracts if changed, and affected UI copy
      describe the same calendar and distinguish the five-symbol research panel
      from the nine-symbol eligible source set.
- [x] Focused boundary, fold, gate, identity, exposure, and route tests pass;
      no production research or holdout run occurs.

## Non-goals

No strategy search, candidate selection, economic requalification, holdout
execution, research-artifact deletion, Paper/Testnet/live action, or expansion
of the five-symbol Ticket 17 panel.

## Answer

The current calendar is versioned as `development-holdout-calendar/v2` and
derives 22 training months, four non-overlapping 3-month tests, and a 10-month
reserved interval from one backend-owned geometry. The verified 44-month source
starts 2023-04-01 UTC; development ends 2026-02-01 UTC and the reserved
interval ends 2026-12-01 UTC. Rolling and expanding positive-quarter gates
require 3 of 4. Monetary, cycle, fee, execution, and risk thresholds remain
unchanged. Ticket 16/17 methodology identities, Ticket 18/20 validators, the
holdout handoff identity, and the Studio calendar identity reject legacy
evidence for new admission. Prior records remain readable as historical
artifacts. Ticket 114 still blocks an unseen-holdout claim for exposed data.

Verification on the combined tree: 117 focused Ticket 16/17/18/20/101 engine
tests passed; Ticket 102 identity 33 passed; Ticket 103 atomic holdout 32
passed; Ticket 114 exposure and gate 13 passed; Ticket 59 candidate-calendar,
selection, and projection subset 8 passed; the directly affected Ticket 46
route/provenance test passed. Ruff and `git diff --check` passed. The V2
component test could not run because this worktree lacks installed dependencies
and the temporary dependency link was denied. No production research,
reserved-interval evaluation, candidate qualification, or live action ran.
