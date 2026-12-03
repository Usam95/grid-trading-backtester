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
`codex/regime-aware-research-studio-migration`; the feature branch remains
unmerged. The final capacity report is BOUNDED for the measured Search source,
dependencies, workload, build, and workstation. It binds source revision
`fb1f969b62451c2d7b556f3313643dfa0883109c`, source identity
`sha256:1364bbb999f6a77001481dfb9823a8b85193c9c1592206e3531fd5a56e69cd28`,
`uv.lock` identity
`sha256:6de9f27afd4830b1cc03ce9a3072db00b5b17df1e86fccd88c5e6f57fff534b5`,
workload identity
`sha256:8d5108f70a6e0a5f8156224257d2e9597c845b29465194795f8a0b2f98a605c3`,
and workstation identity
`sha256:6e58472ffe0d3d365dcd3c38f6ad45e6f1005b062e8701f3b22c5e28e07290df`
(Windows 11, AMD64, CPython 3.12.10/64-bit, 16 logical CPUs). The report
identity is `sha256:bd8bba0f886beea6b214ff00733ca4bdbf1a512f56b6abfff23be67ada29d6b2`.

### Capacity identity findings

The predecessor evidence was stale for the current source revision and
dependency identity. Ticket 104 changed five Search execution/admission files:
`backend/app.py`, `research_search_parallel.py`, `research_search_service.py`,
`schemas.py`, and `studio_runs.py`; the workstation identity was unchanged.
The earlier dependency identity included unrelated frontend lockfiles, while
the current dependency input is `uv.lock`. Source text line endings are now
normalized. Documentation, frontend source/lockfiles, tests, and reports do not
participate in Search source identity.

The first Ticket 105 identity scope omitted actual Search worker and transitive
executor imports. Its 70-file v3 expansion omitted parent package initializers,
which Python executes before imported leaf modules; v4 expanded to 88 files.
Final review found the closure test also missed resolvable local submodules
written as `from package import submodule`. Schema v5 now binds 94 explicit
files, including those package aliases, `backend/service.py`,
`gridlab/api/canonical_translation.py`, and the imported GridLab research
modules. `studio_analysis` imports the broad `backend.service` module, whose
top-level imports pull additional GridLab research dependencies into the Search
closure. The regression follows direct imports, parent package initializers,
and resolvable package aliases; it rejects untracked or dynamic imports.

Documentation, frontend source/locks, tests, and reports are outside Search
source identity, so changes confined to those areas do not force
requalification. A change to any scoped file invalidates the source digest at
whole-file granularity, including an unrelated hunk in mixed modules such as
`app.py`, `schemas.py`, `service.py`, or `panel_robustness.py`. A development or
test dependency version change in `uv.lock` also changes dependency identity.
These are confirmed conservative invalidation cases. Requalification took
13.402 seconds because historical large-workload measurements were reused and
only the bounded 32-trial Search/store probe was repeated. It sealed 32
artifacts and reused all 32 after restart. That measured cost does not require
an architectural change for this bounded use. If it becomes material, split
Search-required logic from broad service modules and maintain a backend runtime
dependency lock; do not weaken identity verification. The 10,000-trial full
canonical replay remains `UNQUALIFIED`.

Admission binds the Search implementation and compatible source revision,
backend dependency lock, workload/capacity-boundary/data/Search/build/report
identities, and workstation identity. It checks execution mode, available bars,
requested/replayable/projected trial counts, raw combinations, finalists, and
estimated storage. Workstation identity includes OS, architecture, processor,
Python implementation/version/bitness, and CPU count. Per-trial execution
provenance separately binds engine/build, project configuration, dataset/range,
benchmark, normalized search family/domains, policy, and seed.

A single-trial plan uses the same BOUNDED capacity evidence and fail-closed
production admission decision as larger declared workloads, with its actual
demand checked against the declared limits. The architecture has no separate
lightweight validation evidence class. The existing bounded profile does admit
strictly bounded validation Search while preserving production admission
checks. Validation remains `VALIDATION_ONLY`; it cannot authorize candidate
promotion. The smoke lifecycle's `winner_eligible=1` is a
technical Search-result flag, not promotion authority. Current Studio candidate
selection has no direct Search-job-to-candidate route and requires separately
bound Ticket 16-18 evidence and hard gates. Any future direct linkage must
persist and enforce validation purpose.

### Actual Ticket 104 Search profiles

Both profiles ran from clean source revision
`9e61fa55a849206f426aacd5e4aa562e2dcbf6b6` through the authoritative durable
Research Search service and actual process workers. Parameter validation,
static feasibility, configuration deduplication, durable submission, planned/
executed/completed accounting, and sealed artifact materialization and
retrieval passed. Smoke admitted/completed 1/1 trials and retrieved ordinal 0.
Integration admitted/completed 2/2 distinct configurations (`grid.levels` 8
and 10), configured two workers with an active-worker high-water of two, and
retrieved artifacts at ordinals 0 and 1. The planner executed its configuration
identity deduplication pass for both configurations; it recorded two distinct
configuration identities and zero duplicate, invalid, or rejected trials.
Search result, configuration, dataset/range, engine/build, manifest, and
artifact identities are preserved in the readiness report. Both profiles are
`VALIDATION_ONLY`.

| Measurement | Smoke | Integration |
| --- | ---: | ---: |
| Measured outer wall | 13.272s | 162.737s |
| Runner-reported wall | 12.866s | 162.210s |
| Cold Search startup | 3.106s | 4.334s |
| Canonical Search stage | 7.015s | 12.225s |
| Trial worker duration | 3.388s | 4.020s / 8.036s (ordinal 0 / 1) |
| Trial end-to-end duration | 3.557s | 4.167s / 8.160s (ordinal 0 / 1) |
| Canonical replay | 1.427s | 1.426s / 5.549s (ordinal 0 / 1) |
| Artifact encoding | 0.329s | 0.739s / 0.362s (ordinal 0 / 1) |
| Artifact materialization | 0.060s | 0.160s |
| Peak process-tree memory | 652,247,040 B | 1,453,293,568 B |
| Persisted run storage | 1,693,815 B | 2,422,321 B |
| Peak temporary storage | 0 B | 4,428,538 B |
| Profile target / headroom | 60s / 46.728s | 300s / 137.263s |

The process-parallel contract passed in 117.796s under its 190s bound
(72.204s headroom). The bound remains conservative because an earlier isolated
run took 165.392s. Candidate-evidence controls took 19.727s, and synthetic
atomic holdout/package controls took 5.125s; neither accessed the production
holdout. Integration used 162.737s of its 300s target, leaving 137.263s. Its
CLI exits 1 because later walk-forward, panel, candidate, holdout, and package
stages remain blocked or unimplemented; actual Search passed. No independent
GridLab execution is used as evidence for this Search result. Integration
per-trial timings are concurrent ordinals, not serial throughput estimates.

The next actual integration blocker is development walk-forward: the only
verified pre-holdout input is the one-month SOLEUR 2021-05 partition and cannot
satisfy production calendar requirements. The five-symbol panel archive is
also absent. Candidate-specific Ticket 16-18 handoff, project-scoped holdout
evaluation, and package routes remain later blockers.

Focused checks: Ticket 92 capacity tests **15 passed**; Ticket 104 runner tests
**9 passed**; Ruff passed for modified Python files. Ticket 57 results tests
passed 10 cases excluding `test_result_identity_binds_the_persisted_evidence_payload`,
which fails on both this branch and the clean Ticket 104 baseline because
terminal job snapshots are immutable; Ticket 105 does not change that contract.
The stale-identity regression continues to deny admission. No production
capacity/resource limit, financial threshold, dataset rule, or candidate
requirement changed. The locked production holdout was not accessed, no
large-scale research campaign was started, and no operational authority was
granted.

Updated reports: `analysis-reports/ticket-104-research-e2e-readiness.md/.json`
and `analysis-reports/research-capacity-qualification.md/.json`. Final profile
and measurement JSON/logs remain under `.artifacts/research-e2e/` and
`.artifacts/ticket105-measurements/`. Ticket 106 and other follow-up
implementation work were not started.
