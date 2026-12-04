# 9. Architectural decisions

**Status:** decision index; detailed accepted decisions currently live mainly in specifications

## Established decisions

| Decision | Current record |
| --- | --- |
| Validation-first MVP boundary | `analysis/mvp-scope.md` |
| Deterministic core and inward dependency direction | `analysis/architecture-quality-requirements.md` |
| Exact accounting and evidence-preserving reconciliation | `analysis/accounting-and-reconciliation-spec.md` |
| Historical validation and promotion gates | `analysis/validation-and-promotion-spec.md` |
| Online runtime, recovery, and mode isolation | `analysis/online-runtime-and-recovery-spec.md` |
| Additive canonical exact order decisions | [`docs/adr/001-additive-canonical-order-decisions.md`](../adr/001-additive-canonical-order-decisions.md) |
| Trust-separated Operator Studio | `analysis/operator-workflows-and-ui-spec.md` |
| Minimal single-node Azure topology | `analysis/azure-minimal-deployment-spec.md` |
| Security and secret management | `analysis/security-and-secret-management-spec.md` |
| Release, verification, and migration | `analysis/verification-release-and-migration-spec.md` |

## ADR policy

New hard-to-reverse architectural choices should receive a concise record under
`docs/adr/` containing context, decision, alternatives, consequences, status,
and superseding relationship. A specification may remain the detailed source;
the ADR records the decision and points to that source rather than duplicating it.

## Decision status

Accepted design is not the same as implemented behavior or deployment
qualification. Every decision page must identify which claim it makes.
