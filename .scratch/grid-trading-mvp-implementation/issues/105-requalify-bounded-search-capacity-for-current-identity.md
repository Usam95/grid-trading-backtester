# 105 — Requalify bounded Search capacity for the current identity

**Type:** verification / bounded-search capacity / workstation evidence

**Blocked by:** 104 — Establish fast end-to-end research pipeline validation.

**Status:** resolved

## Objective

Refresh the existing bounded Search capacity qualification for the exact current
source and workstation identity so the production admission boundary can make a
valid decision. Ticket 104 recorded the current fail-closed rejection:
`capacity evidence is not valid for the current workstation/source identity`.

## Acceptance criteria

- [x] Record the source commit/tree, dependency identity, workstation identity,
      bounded workload, resource observations, and qualification result.
- [x] Run the existing capacity qualification mechanism and demonstrate that a
      one-configuration preview is evaluated against the current identity.
- [x] If the declared workload is admitted, execute and retrieve its durable
      Search result and immutable artifact; if rejected, preserve the exact
      reason and leave downstream stages blocked.
- [x] Verify a stale or mismatched identity still fails closed.
- [x] Do not change trial/capacity limits, financial thresholds, dataset rules,
      or candidate admission requirements to obtain a pass.
- [x] Do not consume the locked production holdout or grant operational authority.
- [x] Update the capacity report with measured evidence and scope limits.

## Non-goals

- Increasing the qualified search envelope or claiming full-scale capacity.
- Profitability claims, candidate promotion, or Paper/Testnet/live operation.

## Answer

Resolved on `codex/ticket-105-requalify-bounded-search-capacity`, based on
`codex/regime-aware-research-studio-migration`. The capacity report now binds
source revision `44285bdab58fc7632ff691db945e1acfff1da598`, Search source-scope
identity `sha256:cc209f58c90844374cd2262b2eb08a9e5ef514b94f65d47d230e9d6b45f3234e`,
`uv.lock` dependency identity
`sha256:6de9f27afd4830b1cc03ce9a3072db00b5b17df1e86fccd88c5e6f57fff534b5`,
workstation identity
`sha256:6e58472ffe0d3d365dcd3c38f6ad45e6f1005b062e8701f3b22c5e28e07290df`,
and workload identity
`sha256:8d5108f70a6e0a5f8156224257d2e9597c845b29465194795f8a0b2f98a605c3`.
The final requalification took 17.072 seconds, reused historical large replay
measurements, and reran only the bounded 32-trial Search service/store probe.

The old qualification was invalid because Ticket 104 changed five declared
Search execution/admission source files; the workstation was unchanged. The
capacity identity now normalizes source line endings, hashes only Search and
canonical execution source, and uses `uv.lock` without frontend lockfiles.
Documentation, frontend source/locks, tests, and reports do not trigger Search
scope dirtiness. The whole `uv.lock` still means development dependency changes
can invalidate evidence; a runtime-only dependency closure is a future design
refinement if that proves costly. Whole-file hashing also means an unrelated
hunk inside a mixed capacity-scope file such as `app.py` or `schemas.py` can
invalidate evidence. This is a confirmed conservative false-positive mechanism,
but the measured refresh took 17.072 seconds because historical large-workload
evidence was reused. If that cost grows, isolate capacity-critical contracts in
a small module and use an exact backend runtime dependency closure; do not weaken
identity checks. A one-trial selected-configuration plan uses the same BOUNDED
calibration as larger workloads; no separate validation admission class or
bypass was added.

Ticket 104 smoke admitted and completed 1/1 planned Search trials in 21.303
seconds. Integration admitted and completed 2/2 distinct configurations
(`grid.levels` 8 and 10) in 211.555 seconds. The authoritative durable Search
service executed the trials using actual process workers; the integration job
configured two and observed an active-worker high-water of two. Both immutable
artifacts were sealed and persisted; the ordinal-0 artifact was retrieved
through the overview endpoint. Trial accounting and execution/data/configuration
identities are recorded in the updated readiness reports. Both profiles remain
`VALIDATION_ONLY`, and candidate admission remains false.

The stale-identity regression still denies a one-trial plan. No capacity limits,
financial thresholds, dataset rules, or candidate requirements changed; the
locked holdout was not accessed. The 10,000-trial full canonical replay remains
unqualified. Updated human and machine reports are
`analysis-reports/ticket-104-research-e2e-readiness.md/.json` and
`analysis-reports/research-capacity-qualification.md/.json`.

Focused checks: Ticket 92 capacity module 14 passed; Ticket 104 runner module 8
passed; Ticket 57 workspace tests excluding one baseline failure 10 passed;
Ruff passed. `test_result_identity_binds_the_persisted_evidence_payload` also
fails on the clean Ticket 104 baseline because terminal job snapshots are
immutable; Ticket 105 leaves that contract unchanged. Integration's CLI exits
1 only for downstream walk-forward, panel, candidate, holdout, and package
stages that remain honestly blocked or unimplemented.
