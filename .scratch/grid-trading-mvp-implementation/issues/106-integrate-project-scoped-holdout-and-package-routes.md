# 106 — Integrate project-scoped holdout and package routes

**Type:** backend integration / candidate handoff / holdout integrity

**Blocked by:** 60 — Record candidate decisions and prepare handoff; 103 — Enforce atomic holdout consumption and package admission.

**Status:** ready-for-agent

## Objective

Connect the exact backend-owned candidate handoff to the existing Ticket 103
atomic holdout/package store through project-scoped Research Studio APIs.
Ticket 104 confirmed that the project API currently lacks
`/api/studio/research/projects/{project_id}/holdout/evaluate` and
`/api/studio/research/projects/{project_id}/packages`. Implement the missing
integration only after Ticket 60 supplies the exact candidate decision/handoff.

## Acceptance criteria

- [ ] Resolve a project-scoped handoff to one exact eligible candidate,
      configuration, development evidence set, and holdout identity.
- [ ] Use the existing Ticket 103 durable store and transaction boundary; do
      not add a second registry or browser-owned source of truth.
- [ ] Claim the candidate family atomically before either holdout runner starts;
      a competing candidate receives a durable conflict without holdout results.
- [ ] Keep minute/event results indivisible and bind package preparation,
      sealing, transfer, verification, and admission to independently observed
      artifact hashes.
- [ ] Missing, stale, contradictory, fixture-only, or ineligible evidence fails
      closed before holdout or package access.
- [ ] Add route-level positive and negative tests with isolated synthetic
      holdout data, restart/reopen and race coverage, and no Paper authority.
- [ ] Do not read or consume the real locked production holdout.
- [ ] Document route identities, persistence, failure outcomes, and integration
      evidence; preserve the existing no-live-authorization contract.

## Non-goals

- Implementing the full scope of Tickets 58–61.
- Relaxing candidate gates, consuming production holdout data, or starting
  Paper/Testnet/live operation.
