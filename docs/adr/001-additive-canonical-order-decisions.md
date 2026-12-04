# ADR 001: Additive canonical exact order decisions

**Status:** Accepted design; local producer implemented, online runtime integration pending
**Date:** 2026-12-04
**Scope:** Canonical strategy decisions shared by historical execution and future online Paper

## Context

The legacy historical strategy emits float-valued order actions and has existing
historical artifacts whose schema and interpretation must remain stable. Online
Paper also needs exact, provenance-bound requested orders. A second Paper-only
strategy would allow sizing, filters, pairing, and fill reactions to diverge.
Exact requested orders also must remain distinct from venue-shaped accepted
terms and later accounting effects.

## Decision

Add an opt-in, versioned exact decision path in the canonical domain. Its v1
contract is `OrderDecisionInput` with a source-identified `DecisionCause`, and
`OrderDecision` containing ordered `ExactOrderIntent` values or an explicit
refusal. Exact decimal price and quantity values and content-derived identities
bind the run, allocation, active epoch, rung/pair, fee and venue-rule identities,
and causal input. A strategy intent identity is independent of dispatch attempt
and reconnect generation.

The exact producer is the sole strategy-policy authority for adapters that opt
into this path. Historical and online adapters consume its decisions. Existing
historical v1 artifacts and the default legacy path retain their schema and
interpretation. Canonical adaptation policy remains responsible for adaptation
observations and decisions; guarded epoch-transition policy remains responsible
for cancellation, reconciliation, replacement-plan validation, and activation.
The producer consumes the resulting active exact epoch and transition state; it
does not create an alternate regime or epoch-transition policy.

The contract describes requested orders only. Venue acceptance must bind exact
accepted price, quantity, and venue order identity to the request and its run,
epoch, and rung provenance. Fills and allocation effects follow through the
canonical accounting boundary; they are not created by the decision producer.
Mode adapters may implement environment-specific acceptance and fill semantics,
but may not choose strategy policy. Paper simulation does not grant Testnet or
live authority.

The opt-in historical adapter supports validated fixed-quote, long,
BUY-initial execution with an admitted exact epoch and canonical adaptation
decision. Its v2 inputs carry current safety and epoch-transition evaluations;
ordinary active-grid replacement uses safety authority, while an active
transition uses transition-specific permissions. Legacy filter, exit,
recentering, and independently evaluated regime policies are unsupported in
this adapter and fail closed. An inactive activation rung has no initial order.
Bootstrap acquisition without canonical rung provenance and unsupported partial
grid fills remain refused. This matrix is an implementation limit, not a claim
that the full desired policy or online parity is implemented.

## Alternatives considered

- Convert legacy float actions to exact values after the strategy decision.
  Rejected because post-hoc quantization cannot establish exact decision
  provenance or a shared policy boundary.
- Implement a second online strategy. Rejected because it duplicates policy and
  cannot demonstrate historical/online intent parity.
- Replace the existing historical path and rewrite its artifacts. Rejected
  because it would change established historical artifact interpretation.

## Consequences

- Exact mode is additive and opt-in; callers must supply identity-bound exact
  epoch, cause, and allocation state.
- The historical adapter's supported policy matrix must remain explicit and
  fail closed outside its supported cases.
- The local historical adapter and direct canonical producer can compare the
  same exact input and output. Ticket 108 owns wiring its online runtime to
  this producer and proving historical/online decision parity before Paper
  placement or economic effects are enabled. A direct producer call is not
  evidence that the online runtime consumes it.
- Existing v1 artifacts are not migrated or retroactively requalified. Any
  future durable incompatible decision/runtime state requires explicit
  version-aware recovery or frozen reconciliation; no implicit remapping.

## Supersession

This decision is not superseded. Ticket 117 and its implementation evidence are
the detailed evolving record; this ADR records the accepted architecture and
its current implementation limits.
