# 104 — Establish fast end-to-end research pipeline validation

**Type:** integration / verification / research readiness

**Blocked by:** None.

**Status:** resolved

## Objective

Provide one bounded CLI with smoke, integration, and recovery profiles that
exercises the real backend and canonical execution boundaries using isolated,
permanently non-qualifying validation data. Each workflow stage must be
reported as `PASSED`, `FAILED`, `BLOCKED`, `NOT_IMPLEMENTED`, or
`NOT_APPLICABLE`; downstream work cannot pass after an upstream block. Preserve
reports and worker logs, bind source/dependency/data/configuration/engine
identities, record resource and timing facts, and expose confirmed integration
gaps without weakening any production gate.

## Acceptance criteria

- [x] A single CLI supports bounded `smoke`, `integration`, and independently
      executable `recovery` profiles.
- [x] Each profile uses isolated state, preserves machine-readable and
      human-readable reports, and refuses to overwrite a non-empty report path.
- [x] Profiles require no manual database preparation; the verified local
      archive prerequisite for smoke/integration is documented, and its absence
      produces an explicit `BLOCKED` dataset result.
- [x] All 20 declared workflow stages have an evidence-backed status; blocked
      dependencies cannot be reported as passed.
- [x] Smoke uses the durable Studio APIs, validated configuration/data, a real
      canonical GridLab execution, persistence, retrieval, lifecycle, and
      accounting checks.
- [x] Integration runs bounded candidate/evidence and atomic holdout/package
      contract controls; synthetic scope is explicit and does not qualify a
      candidate.
- [x] Recovery covers worker failure, cancellation, restart/reattachment,
      artifacts/holdout integrity, and duplicate/lost-trial prevention.
- [x] The current capacity block and missing candidate/holdout/package Studio
      boundaries are surfaced; production admission limits and financial rules
      are unchanged.
- [x] No production holdout is opened or consumed and validation evidence
      cannot authorize candidate promotion or operational use.
- [x] Measured profile wall times and stage-level evidence are recorded, and
      confirmed work is split into follow-up tickets 105 and 106.
- [x] Focused runner regressions, recovery contracts, and Ruff checks pass.

## Answer

Implemented on `codex/ticket-104-research-e2e-validation`, based on integration
commit `c8ba39dfd985421bead655fae315dc2ff29f888a`. Implementation commit:
`1f8770df8b57886ef9b3cb39cb4b8dc15b9582fb` (`test(research): establish fast
end-to-end pipeline validation`). The branch is not merged.
The reusable entry point is `tools/verify_research_e2e.py`; usage and limits are
documented in `docs/testing/research-e2e-validation.md`. The evidence-backed
stage matrix, identities, resource measurements, and readiness verdict are in
`analysis-reports/ticket-104-research-e2e-readiness.md` and its JSON companion.

The final smoke/integration/recovery reports bind source tree identity
`20a038c7ce7959a02814648a3770640533593786553ef83d9fcb204a82b676a8` and
dependency identity `4a50bf228d49e52a71ac0873399441fd51be6b512128871c2e4080bfe43df27e`.
Smoke completed in 7.742s against a 60s target, integration in 119.059s against
a 300s target, and recovery in 162.766s against a 1,200s bound. Smoke/integration
returned exit 1 because Search capacity admission was correctly blocked; recovery
returned 0 with all five groups passing. Warm same-worker replay was not
measured. The final six-test runner module and Ruff passed after the bounded
timeout-cleanup fallback was hardened.

The current capacity qualification is invalid for this source/workstation
identity. Search submission and its immutable artifact service were therefore
not reached. One verified SOLEUR month is insufficient for production
walk-forward and five-symbol panel evidence. Candidate handoff is not connected
to project-scoped atomic holdout/package routes; the Ticket 103 store and
candidate gate contracts pass only at their isolated contract boundaries.
These are readiness findings, not claims that a candidate qualifies. No real
locked holdout was read, no candidate was promoted, and no Paper, Testnet, or
live authority was created.

Smoke and integration need a local verified SOLEUR archive partition. With no
archive, the runner still creates an actionable `BLOCKED` report but cannot
exercise the data-to-run path; no manual database preparation is needed.

Ticket 105 owns current-identity capacity requalification. Ticket 106 owns the
project-scoped route integration and depends on Tickets 60 and 103. The
unprivileged local API startup timeout and the first recovery test-only failures
were preserved; the final profile reports, worker logs, and focused regressions
are also preserved under `.artifacts/research-e2e/`. The feature branch is not
merged.
