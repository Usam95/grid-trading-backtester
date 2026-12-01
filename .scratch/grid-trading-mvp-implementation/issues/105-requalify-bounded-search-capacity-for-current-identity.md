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
`fc6f6db35915538bf027c6236a712ec547cc4b7f`, source identity
`sha256:7f409c1c7bbdae16ae34a2dd7142ec7e18b5bdbbe9376c5aec6a53145060477f`,
`uv.lock` identity
`sha256:6de9f27afd4830b1cc03ce9a3072db00b5b17df1e86fccd88c5e6f57fff534b5`,
workload identity
`sha256:8d5108f70a6e0a5f8156224257d2e9597c845b29465194795f8a0b2f98a605c3`,
and workstation identity
`sha256:6e58472ffe0d3d365dcd3c38f6ad45e6f1005b062e8701f3b22c5e28e07290df`
(Windows 11, AMD64, CPython 3.12.10/64-bit, 16 logical CPUs). The report
identity is `sha256:0a8fc517c946220f8524d866620f4a0218012d00a3f91e9b29b603defb681d9b`.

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
executor imports. Its 70-file v3 expansion still omitted parent package
initializers, which Python executes before imported leaf modules. The final
schema v4 closure has 88 explicit files, including GridLab root, engine, core,
API, strategy, and research package initializers and their imported modules.
`test_search_executor_import_closure_is_capacity_scoped` follows local imports
and enqueues every parent package initializer; it rejects untracked or dynamic
imports. A change to any scoped file invalidates the source digest at whole-file
granularity, even an unrelated hunk in mixed modules such as `app.py` or
`schemas.py`. A development or test dependency version change in `uv.lock` also
changes dependency identity. These whole-file and lockfile invalidations are
confirmed conservative behavior. Refresh took 12.735 seconds with historical
large-workload evidence reused; the bounded 32-trial Search/store probe was
rerun, sealing 32 artifacts and reusing all 32 after restart. The 10,000-trial
full canonical replay remains `UNQUALIFIED`.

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
`67e315fee0d76cf37cf33b6b1c5ffe11276e8bb4` through the authoritative durable
Research Search service and actual process workers. Parameter validation,
static feasibility, configuration deduplication, durable submission, planned/
executed/completed accounting, and sealed artifact materialization and
retrieval passed. Smoke admitted/completed 1/1 trials and retrieved ordinal 0.
Integration admitted/completed 2/2 distinct configurations (`grid.levels` 8
and 10), configured two workers with an active-worker high-water of two, and
retrieved artifacts at ordinals 0 and 1. Search result, configuration,
dataset/range, engine/build, manifest, and artifact identities are preserved in
the readiness report. Both profiles are `VALIDATION_ONLY`.

| Measurement | Smoke | Integration |
| --- | ---: | ---: |
| Measured outer wall | 13.474s | 125.133s |
| Runner-reported wall | 13.146s | 124.187s |
| Cold Search startup | 3.358s | 4.190s |
| Canonical Search stage | 6.990s | 10.737s |
| First trial worker duration | 3.333s | 6.632s |
| Subsequent trial worker duration | n/a | 3.456s |
| First trial end-to-end duration | 3.433s | 6.731s |
| Subsequent trial end-to-end duration | n/a | 3.543s |
| First / subsequent canonical replay | 1.482s / n/a | 4.683s / 1.429s |
| Artifact encoding (first / subsequent) | 0.321s / n/a | 0.311s / 0.308s |
| Artifact materialization | 0.134s | 0.131s |
| Peak process-tree memory | 653,324,288 B | 1,440,432,128 B |
| Persisted run storage | 1,693,807 B | 2,426,415 B |
| Peak temporary storage | 0 B | 4,428,538 B |
| Profile target / headroom | 60s / 46.526s | 300s / 174.867s |

The process-parallel contract passed in 88.157s under its 190s bound
(101.843s headroom). The bound remains conservative because an earlier isolated
run took 165.392s. Candidate-evidence controls took 13.547s, and synthetic
atomic holdout/package controls took 4.697s; neither accessed the production
holdout. The integration wrapper exits 1 because later walk-forward, panel,
candidate, holdout, and package stages remain blocked or unimplemented; actual
Search passed. No independent GridLab execution is used as evidence for this
Search result.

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
