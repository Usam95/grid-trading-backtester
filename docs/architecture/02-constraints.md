# 2. Constraints

**Status:** accepted MVP constraints

## Product and venue

- Binance Spot is the only executable MVP venue.
- One configured symbol and at most one active live grid are supported.
- One operator controls the system.
- Trading uses owned inventory only: no borrowing, shorting, leverage, margin,
  futures, or options.
- The MVP uses one static grid with arithmetic or geometric spacing, fixed quote
  sizing, and non-compounded profit.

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

Adaptive grids, multiple active live grids, multiple live symbols, compounded
sizing, additional executable venues, multi-user SaaS, and high availability
require separately accepted scope and validation.

## Primary repository sources

- `analysis/mvp-scope.md`
- `analysis/architecture-quality-requirements.md`
- `analysis/risk-and-safety-spec.md`
