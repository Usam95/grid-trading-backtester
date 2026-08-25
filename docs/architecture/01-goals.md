# 1. Introduction and goals

**Status:** accepted product boundary; implementation completeness varies by capability

## Mission

Gridlab exists to build enough practical and technical understanding to judge,
validate, and safely operate a personal Binance Spot grid-trading system. It must
make base and quote assets, grid inventory, rungs, fills, fees, paired cycles,
and terminal disposal explainable from identified evidence.

## MVP goals

The validation-first MVP aims to provide:

- fast historical backtesting;
- deterministic recorded-event replay;
- a Production-Data Paper Run;
- one shared deterministic strategy decision core;
- a venue adapter and safety boundary that cannot submit production orders
  without promotion evidence and explicit operator activation; and
- a typed Operator Studio for research evidence and bounded operations.

The first deployable milestone exposes research, replay, and Production-Data
Paper Run capabilities.
Real-money activation is a gated milestone of the same architecture, not a
second engine and not an automatic consequence of deployment.

## Stakeholders and concerns

| Stakeholder | Primary concerns |
| --- | --- |
| Operator | Understandable evidence, explicit authority, safe controls, recovery |
| Maintainer | Clear ownership, deterministic tests, traceable decisions, controlled change |
| Researcher | Reproducible datasets, configurations, costs, evidence, and comparisons |
| Runtime developer | Idempotent commands, reconciliation, isolation, fail-closed recovery |
| Infrastructure operator | Least privilege, bounded cost, backup, restore, monitoring |

## Non-goal

No backtest, research result, candidate package, installation, or deployment is
itself permission to trade real funds.

## Primary repository sources

- `MISSION.md`
- `analysis/mvp-scope.md`
- `analysis/architecture-quality-requirements.md`
