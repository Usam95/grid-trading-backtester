# 2. Constraints

**Status:** Implemented

## Product and venue

- Binance Spot is the only executable MVP venue.
- One configured symbol and at most one active live grid are supported.
- One operator controls the system.
- Trading uses owned inventory only: no borrowing, shorting, leverage, margin,
  futures, or options.
- The strategy and research MVP uses one
  [regime-aware adaptive grid](../domain/trading-engine/regime-aware-adaptive-grid-lab.md)
  governed by one immutable strategy configuration. Its past-only adaptation
  policy may derive a succession of immutable grid plan epochs; bounds and rungs
  change only through a guarded grid epoch transition after cancellation,
  late-fill reconciliation, replacement-plan validation, and activation gates
  complete.
- Grid plan epochs use fixed quote principal. Accumulated net cycle profit remains
  uncommitted quote rather than automatically compounding future rung sizing.

## Safety, accounting, and evidence

- Unknown order, asset, accounting, market-continuity, or recovered state fails
  closed.
- Asset accounting uses exact source-decimal quantities and the actual fee asset.
- A grid allocation is isolated from manual or other-algorithm activity.
- Canonical events and immutable configuration, dataset, command, and evidence
  identities are authoritative; screens and reports are rebuildable projections.
- No frontend may recalculate financial evidence or grant Production-Data Paper
  Run, Testnet Run, or live-trading authority.
- Restart never implies automatic trading resume.

## Technology and deployment

- `gridlab` and `gridlab-studio` are the canonical foundations.
- Legacy projects are characterization sources, not runtime dependencies.
- The initial online target is a low-cost, single-node Azure deployment, not
  application-level high availability.
- The domain core must remain independent of FastAPI, React, SQLite, Binance
  SDKs, operating-system services, and Azure APIs.

## Deliberately deferred

Multiple active live grids, multiple live symbols, compounded sizing, additional
executable venues, multi-user SaaS, and high availability require separately
accepted scope and validation. The implemented regime-aware research and replay
path does not itself grant Production-Data Paper Run, Testnet Run, or live-trading
authority; each online mode requires its own admission and evidence.

## Primary repository sources

- `docs/domain/trading-engine/regime-aware-adaptive-grid-lab.md`
- `analysis/architecture-quality-requirements.md`
- `analysis/risk-and-safety-spec.md`

`analysis/mvp-scope.md` is the historical static-grid baseline. It remains useful
as provenance, but its strategy-family boundary has been superseded by the
implemented regime-aware adaptive-grid increment.
