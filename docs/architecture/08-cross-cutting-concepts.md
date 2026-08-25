# 8. Cross-cutting concepts

**Status:** normative concepts; implementation coverage varies by subsystem

## Determinism and mode parity

Equivalent canonical inputs and state must produce equivalent decisions across
simulation, replay, Paper trading, and online decision harnesses. The modes do not
promise identical fills because their execution evidence differs.

## Identity and provenance

Datasets, configurations, builds, candidates, packages, runs, grid plan epochs,
commands, managed orders, and evidence use stable identities. Evidence bundles
are sealed and checksum-verifiable.

## Exact asset accounting

The system accounts for native base and quote quantities, grid allocation,
reservations, actual fee assets, lot provenance, paired rung obligations, and
terminal disposal. Binary floating-point balances and inferred quote-only fees
are not authoritative.

## Isolation and single-writer processing — accepted invariant

Each implemented online mode must own its store, ledger, journal, outbox, run
identity, adapter, and credential scope. Durable ordered ingress, deduplication,
and atomic journal/state/accounting/outbox commits are required to prevent
ambiguous ownership. The deterministic fake-runtime foundation exercises this
seam; Production-Data Paper Run, Testnet Run, and live-trading deployments still
require their own acceptance evidence.

## Lifecycle, safety, and reconciliation

Process lifecycle, grid lifecycle, safety posture, reconciliation status,
service readiness, and decision readiness remain separate facts. Reconciliation
preserves evidence and never repairs a disagreement by overwriting history.

## Evidence and observability

The decision-complete journal is distinct from diagnostic logs. Metrics,
incidents, alerts, captured evidence, retention, and preservation holds link to
durable business identities without exposing secrets.

## Security and authority

Operator commands are authenticated, expiring, scoped, and idempotent. Venue
credentials are mutually exclusive by environment and do not enter Studio,
candidate packages, diagnostics, or source control.

## Resource bounds

Jobs and online queues are bounded. Resource pressure must preserve authoritative
facts and freeze unsafe decisions rather than silently dropping work.
