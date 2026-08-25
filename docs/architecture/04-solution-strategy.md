# 4. Solution strategy

**Status:** accepted strategy; individual implementation stages are identified in the building-block view

## One deterministic domain core

Grid decisions, accounting transitions, risk decisions, and lifecycle effects
are expressed independently of networks, wall clocks, databases, user
interfaces, venue SDKs, and cloud APIs. Simulation, replay, Paper trading, and online
decision paths reuse that core.

## Ports at material boundaries

Venue, persistence, time, market data, and infrastructure behavior implement
explicit outer ports. Dependencies point toward stable domain contracts.
Controllers, database code, adapters, and UI components do not own trading rules.

## Validation-first progression

The progression is historical simulation, higher-fidelity replay, a
Production-Data Paper Run, bounded Testnet integration, and finally explicitly
authorized live trading. Each stage produces evidence; none
silently inherits authority from the previous stage.

## Evidence before projections

Canonical events, dataset manifests, immutable configurations, command
identities, venue evidence, and sealed bundles explain decisions. Dashboards,
metrics, reports, and caches may be rebuilt and cannot become competing sources
of truth.

## Fail closed

Uncertain order outcomes, gaps, accounting violations, stale inputs, incomplete
recovery, or unexplained reconciliation differences block exposure-increasing
activity. Recovery and activation require fresh evidence and explicit authority.

## Simple deployment with deliberate seams

The initial Azure topology remains small and single-node. Software boundaries
still preserve known seams for strategies, venues, symbols, sizing policies,
persistence, and deployment without building a generic plugin platform or
microservice estate.
