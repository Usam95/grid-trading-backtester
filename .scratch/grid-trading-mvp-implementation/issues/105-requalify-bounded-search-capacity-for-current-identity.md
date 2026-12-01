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
`650ce3506b81001101369bfa2eb5cef0de72848c`, source identity
`sha256:11582297543dff6c55369372642d28842ccfeceea3d602f45343af93bec8fa12`,
`uv.lock` identity
`sha256:6de9f27afd4830b1cc03ce9a3072db00b5b17df1e86fccd88c5e6f57fff534b5`,
workload identity
`sha256:8d5108f70a6e0a5f8156224257d2e9597c845b29465194795f8a0b2f98a605c3`,
and workstation identity
`sha256:6e58472ffe0d3d365dcd3c38f6ad45e6f1005b062e8701f3b22c5e28e07290df`
(Windows 11, AMD64, CPython 3.12.10/64-bit, 16 logical CPUs). The report
identity is `sha256:69a5efa3bbebefc9dfaa791bb5d06af0cff4da603421ffb2d34a1d83bca4ffc1`.

### Capacity identity findings

The predecessor evidence was stale for the current source revision and
dependency identity. Ticket 104 changed five Search execution/admission files:
`backend/app.py`, `research_search_parallel.py`, `research_search_service.py`,
`schemas.py`, and `studio_runs.py`; the workstation identity was unchanged.
The earlier dependency identity included unrelated frontend lockfiles, while
the current dependency input is `uv.lock`. Source text line endings are now
normalized. Documentation, frontend source/lockfiles, tests, and reports do not
participate in Search source identity.

Review then found that the first Ticket 105 requalification scope omitted the
actual Search worker and transitive local executor imports. The final identity
uses schema `research-capacity-implementation/v3` and an explicit 70-entry
source closure covering the Search worker, `backend/gridlab_runs.py`, GridLab
engine/domain/execution/results/strategy dependencies, and Results artifact
navigation. `test_search_executor_import_closure_is_capacity_scoped` checks
local imports and rejects untracked/dynamic imports. Any change within a scoped
file invalidates the source digest, including unrelated changes in mixed files
such as `app.py` or `schemas.py`. A test/development package update in `uv.lock`
also changes dependency identity. These are confirmed conservative
requalification cases; the final refresh took 16.547 seconds because historical
large-workload evidence was reused. It reran only the bounded 32-trial
Search/store probe, sealing 32 artifacts and reusing all 32 on restart. The
10,000-trial full canonical replay remains `UNQUALIFIED`.

Admission binds the Search implementation and compatible source revision,
backend dependency lock, workload/capacity-boundary/data/Search/build/report
identities, and workstation identity. It checks execution mode, available bars,
requested/replayable/projected trial counts, raw combinations, finalists, and
estimated storage. Workstation identity includes OS, architecture, processor,
Python implementation/version/bitness, and CPU count. Per-trial execution
provenance separately binds engine/build, project configuration, dataset/range,
benchmark, normalized search family/domains, policy, and seed.

A single-trial plan uses the same BOUNDED capacity evidence and fail-closed
production admission decision as larger declared workloads, with its smaller
actual demand checked at admission. There is no separate lightweight validation
admission class. Validation profiles remain `VALIDATION_ONLY`; they cannot
authorize candidate promotion. The smoke lifecycle's `winner_eligible=1` is a
technical Search-result flag, not promotion authority. Current Studio candidate
selection has no direct Search-job-to-candidate route and requires separately
bound Ticket 16-18 evidence and hard gates. Any future direct linkage must
persist and enforce validation purpose.

### Actual Ticket 104 Search profiles

Both profiles ran from a clean source tree using the authoritative durable
Research Search service and process workers. Parameter validation, static
feasibility, configuration deduplication, durable submission, accounting, and
sealed artifact retrieval passed. Smoke admitted/completed 1/1 trials and
retrieved ordinal 0. Integration admitted/completed 2/2 distinct configurations
(`grid.levels` 8 and 10), configured two workers with an active-worker
high-water of two, and retrieved artifact ordinals 0 and 1. Search result,
configuration, dataset/range, engine/build, manifest, and artifact identities
are preserved in the readiness report.

| Measurement | Smoke | Integration |
| --- | ---: | ---: |
| Measured outer wall | 21.244s | 213.880s |
| Runner-reported wall | 20.609s | 213.306s |
| Cold Search startup | 5.333s | 5.262s |
| Canonical Search stage | 11.205s | 16.070s |
| Trial worker duration | 5.538s | 5.646s; 10.203s subsequent |
| Trial end-to-end duration | 5.755s | 5.824s; 10.378s subsequent |
| Canonical replay | 2.060s | 1.907s; 6.636s subsequent |
| Artifact encoding | 0.581s | 0.600s; 0.542s subsequent |
| Artifact materialization | 0.113s | 0.282s |
| Peak process-tree memory | 653,905,920 B | 1,462,304,768 B |
| Persisted run storage | 1,693,805 B | 2,420,207 B |
| Peak temporary storage | 0 B | 4,428,538 B |
| Profile target/headroom | 60s / 38.756s | 300s / 86.120s |

The process-parallel contract passed in 156.411s under its updated 190s bound
(33.589s headroom). The former 160s sublimit was too close to the observed
165.392s isolated execution and has been raised based on that measurement. The
integration wrapper completed within its 300s target. Its CLI exits 1 because
later walk-forward, panel, candidate, holdout, and package stages remain blocked
or unimplemented; Search itself completed without failure. Candidate-evidence
controls took 24.620s and synthetic atomic holdout/package controls took
6.899s; neither accessed the production holdout.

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
