# 105 — Requalify bounded Search capacity for the current identity

**Type:** verification / bounded-search capacity / workstation evidence

**Blocked by:** 104 — Establish fast end-to-end research pipeline validation.

**Status:** ready-for-agent

## Objective

Refresh the existing bounded Search capacity qualification for the exact current
source and workstation identity so the production admission boundary can make a
valid decision. Ticket 104 recorded the current fail-closed rejection:
`capacity evidence is not valid for the current workstation/source identity`.

## Acceptance criteria

- [ ] Record the source commit/tree, dependency identity, workstation identity,
      bounded workload, resource observations, and qualification result.
- [ ] Run the existing capacity qualification mechanism and demonstrate that a
      one-configuration preview is evaluated against the current identity.
- [ ] If the declared workload is admitted, execute and retrieve its durable
      Search result and immutable artifact; if rejected, preserve the exact
      reason and leave downstream stages blocked.
- [ ] Verify a stale or mismatched identity still fails closed.
- [ ] Do not change trial/capacity limits, financial thresholds, dataset rules,
      or candidate admission requirements to obtain a pass.
- [ ] Do not consume the locked production holdout or grant operational authority.
- [ ] Update the capacity report with measured evidence and scope limits.

## Non-goals

- Increasing the qualified search envelope or claiming full-scale capacity.
- Profitability claims, candidate promotion, or Paper/Testnet/live operation.
