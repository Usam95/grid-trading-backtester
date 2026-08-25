# Architecture overview

**Structure:** tailored arc42

**Scope:** the complete Gridlab system

**Claim policy:** implemented and accepted-design statements are explicitly separated

Gridlab uses one arc42 architecture description for the whole system. Subsystems
are refined inside the building-block view; operating modes and environments are
described separately in runtime and deployment views.

## Why one architecture description

The engine, Studio, online runtime, venue adapters, and infrastructure cooperate
to produce one evidence and trading-control system. Separate full architecture
documents would duplicate boundaries and make authority difficult to trace.

## The two dimensions

| Dimension | Examples | Primary view |
| --- | --- | --- |
| System structure | Engine, research, Studio backend, frontend, runtime, adapters, infrastructure | [Building blocks](05-building-blocks.md) |
| Operating profile | Local research, fake venue, Production-Data Paper Run, Testnet Run, live trading | [Runtime](06-runtime-view.md) and [deployment](07-deployment-view.md) |

## Source hierarchy

This overview summarizes rather than replaces the repository contracts:

1. Canonical vocabulary in `docs/domain/` for the terms owned by each context
2. Accepted specifications in `analysis/` for architectural and behavioral claims
3. Architectural decisions in `docs/adr/` as they are added
4. Ticket acceptance evidence in `.scratch/grid-trading-mvp-implementation/`
5. Historical audits and research in `analysis-reports/`

When a summary conflicts with a current accepted specification, the accepted
specification is authoritative for the architectural claim and this page must
be corrected. Bounded-context glossaries remain authoritative for terminology;
a vocabulary conflict must be surfaced and resolved rather than silently
overridden.
