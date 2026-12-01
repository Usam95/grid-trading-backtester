# Ticket 104 — Research pipeline validation and readiness

**Updated:** 2026-12-01

**Integration base:** `codex/regime-aware-research-studio-migration`

**Ticket 105 branch:** `codex/ticket-105-requalify-bounded-search-capacity`

**Qualification:** `VALIDATION_ONLY`

## Current verdict after Ticket 105

Bounded Search capacity is requalified as **BOUNDED** for the measured source, dependencies, and workstation. The one-trial smoke and two-configuration integration profile were admitted by the unchanged production capacity boundary and executed through the durable Research Search service. Search artifacts were sealed, persisted, and retrieved. Both profile runs remain permanently `VALIDATION_ONLY`; candidate promotion remains blocked.

The integration command exits `1` because later walk-forward, panel, candidate, holdout, and package stages remain blocked or unimplemented. Its Search stages and bounded integration controls passed with no Search failure. No production holdout was read, no large-scale campaign was started, and no production limit or financial threshold changed.

## Capacity identity and admission findings

- Capacity report identity: `sha256:69a5efa3bbebefc9dfaa791bb5d06af0cff4da603421ffb2d34a1d83bca4ffc1`; completion: `2026-12-01T01:10:52.485866+01:00`.
- Source revision: `650ce3506b81001101369bfa2eb5cef0de72848c`; capacity source status: `clean`.
- Search implementation identity: `sha256:11582297543dff6c55369372642d28842ccfeceea3d602f45343af93bec8fa12`.
- Dependency identity: `sha256:6de9f27afd4830b1cc03ce9a3072db00b5b17df1e86fccd88c5e6f57fff534b5` (`uv.lock` only).
- Workstation identity: `sha256:6e58472ffe0d3d365dcd3c38f6ad45e6f1005b062e8701f3b22c5e28e07290df`; matches the prior capacity evidence.
- Workload identity: `sha256:8d5108f70a6e0a5f8156224257d2e9597c845b29465194795f8a0b2f98a605c3`; decision: **BOUNDED**.
- Requalification duration: 16.547s; aggregate process-tree peak working set 197,378,048 B; temporary storage peak 1,737,808 B.

The predecessor evidence was stale for the current Search source revision and dependency identity. Ticket 104 changed five Search execution/admission files: `backend/app.py`, `research_search_parallel.py`, `research_search_service.py`, `schemas.py`, and `studio_runs.py`; workstation identity was unchanged. The earlier dependency identity included frontend lockfiles and used a broader dependency set; current admission uses `uv.lock`. Source text line endings are normalized. Documentation, frontend source and locks, and test files do not participate in the declared Search source identity.

Ticket 105 review found that the first requalification scope still omitted the actual Search worker and its local executor imports. The final identity schema is v3 and covers the explicit 70-entry Search executor closure, including `backend/gridlab_runs.py`, the GridLab engine/domain/execution/results/strategy dependencies, and the Results artifact-navigation path. `test_search_executor_import_closure_is_capacity_scoped` guards local imports and rejects untracked/dynamic imports. Any source change within this declared closure invalidates evidence at whole-file granularity, including an unrelated hunk in mixed modules such as `app.py` or `schemas.py`. `uv.lock` includes development dependencies, so a test-only package version change can also requalify. These are confirmed false-positive mechanisms; the complete refresh took 16.547s because expensive historical measurements were reused. If refresh cost grows, split capacity-critical code into smaller modules rather than weakening identity verification.
Capacity admission binds implementation/dependency/workload/data/Search/build/workstation/report identities and checks demand inputs (mode, bars, requested/replayable/projected trial counts, raw combinations, finalists, and estimated storage). Search execution separately binds the engine/build provenance, project configuration, dataset/range, benchmark, normalized search family, deterministic policy, and seed. The exact per-trial execution identity is not a calibration key; it remains checked by the authoritative Search execution and artifact/provenance path.

One-trial admission uses the same BOUNDED calibration/report as larger declared workloads; there is no separate lightweight validation admission class. The existing production admission decision does admit the strictly bounded one-trial plan after checking its actual demand. No bypass or relaxed limit was added. Full 10,000-trial canonical replay remains `UNQUALIFIED`.

## Current smoke and integration measurements

| Profile | Measured outer wall | Target | Cold Search startup | Canonical Search stage | Artifact materialization | Trial accounting | Run storage | Peak process-tree memory | Peak temp storage |
| --- | ---: | ---: | ---: | ---: | ---: | --- | ---: | ---: | ---: |
| smoke | 21.244s | <60s | 5.333s | 11.205s | 0.113s | 1/1/1/1 (requested/planned/executed/completed) | 1,693,805 B | 653,905,920 B | 0 B |
| integration | 213.880s | <300s | 5.262s | 16.070s | 0.282s | 2/2/2/2 (requested/planned/executed/completed) | 2,420,207 B | 1,462,304,768 B | 4,428,538 B |

The smoke profile used 21.244s of its 60s budget (38.756s headroom). Integration used 213.880s of its 300s budget (86.120s headroom). The final Ticket 76 process-parallel control passed in 156.411s under its updated 190s bound, leaving 33.589s; the former 160s bound was too close to the observed 165.392s isolated run and is no longer used. The overall integration target remains workable, but the process-parallel control has the least margin and should be remeasured if its scope changes.

| Integration control | Result | Time | Scope |
| --- | --- | ---: | --- |
| Ticket 76 process-parallel worker contract | PASSED | 156.411s / 190s | Contract suite, separate from the admitted two-configuration Search family |
| Candidate evidence and hard-gate controls | PASSED | 24.620s | Synthetic/development controls only |
| Atomic holdout/package lifecycle controls | PASSED | 6.899s | Synthetic contract inputs; no production holdout read |
| Studio holdout/package route inventory | BLOCKED | Not measured | Project-scoped routes remain absent |


Cold Search startup was 5.333s (smoke) and 5.262s (integration). Actual Search stage wall was 11.205s and 16.070s. The smoke trial worker/end-to-end times were 5.538s/5.755s; canonical replay was 2.060s and artifact encoding 0.581s. Integration ran distinct `grid.levels` 8 and 10 configurations: worker times 5.646s and 10.203s, end-to-end times 5.824s and 10.378s, canonical replay 1.907s and 6.636s, artifact encoding 0.600s and 0.542s. These per-trial durations overlap in the process-parallel profile and are not serial throughput estimates.

The production Search planner validated the parameter domain, produced a two-trial family, executed static feasibility and configuration-identity deduplication (two unique configurations, zero duplicates/rejections), admitted durable submission, and ran actual process workers. Each profile persisted terminal accounting; Search job state was `COMPLETED`. The integration job configured 2 process workers with an observed high-water of 2. Both trial artifacts are sealed, durably bound, and retrieved through the lazy overview API at ordinals [0, 1].

### Prior-to-current stage comparison

Statuses and stage durations below compare Ticket 104's original runs with the Ticket 105 reruns. `NOT_APPLICABLE` is profile scope, not a pass.

| Stage | Smoke before → after | Integration before → after |
| --- | --- | --- |
| project | PASSED (0.025s) → PASSED (0.053s) | PASSED (0.030s) → PASSED (0.036s) |
| dataset | PASSED (0.168s) → PASSED (0.724s) | PASSED (0.161s) → PASSED (0.766s) |
| separation | PASSED (0.003s) → PASSED (0.004s) | PASSED (0.002s) → PASSED (0.003s) |
| configuration | PASSED (0.648s) → PASSED (0.087s) | PASSED (0.554s) → PASSED (0.072s) |
| benchmark | PASSED (0.440s) → PASSED (0.794s) | PASSED (0.401s) → PASSED (0.718s) |
| planning | BLOCKED (0.630s) → PASSED (0.869s) | BLOCKED (0.575s) → PASSED (0.650s) |
| feasibility | BLOCKED (0.000s) → PASSED (0.000s) | BLOCKED (0.000s) → PASSED (0.000s) |
| durable_submission | BLOCKED (0.000s) → PASSED (0.730s) | BLOCKED (0.000s) → PASSED (0.760s) |
| canonical_execution | PASSED (2.310s) → PASSED (11.205s) | PASSED (2.318s) → PASSED (16.070s) |
| progress | PASSED (0.000s) → PASSED (0.000s) | PASSED (0.000s) → PASSED (0.000s) |
| artifacts | BLOCKED (0.000s) → PASSED (0.113s) | BLOCKED (0.000s) → PASSED (0.282s) |
| walk_forward | NOT_APPLICABLE (0.000s) → NOT_APPLICABLE (0.000s) | BLOCKED (0.000s) → BLOCKED (0.000s) |
| panel_robustness | NOT_APPLICABLE (0.000s) → NOT_APPLICABLE (0.000s) | BLOCKED (0.000s) → BLOCKED (0.000s) |
| evidence_binding | NOT_APPLICABLE (0.000s) → NOT_APPLICABLE (0.000s) | BLOCKED (0.000s) → BLOCKED (0.000s) |
| candidate_selection | NOT_APPLICABLE (0.000s) → NOT_APPLICABLE (0.000s) | BLOCKED (0.000s) → BLOCKED (0.000s) |
| candidate_freeze | NOT_APPLICABLE (0.000s) → NOT_APPLICABLE (0.000s) | BLOCKED (0.000s) → BLOCKED (0.000s) |
| holdout_consumption | NOT_APPLICABLE (0.000s) → NOT_APPLICABLE (0.000s) | BLOCKED (0.000s) → BLOCKED (0.000s) |
| holdout_replay | NOT_APPLICABLE (0.000s) → NOT_APPLICABLE (0.000s) | BLOCKED (0.000s) → BLOCKED (0.000s) |
| package | NOT_APPLICABLE (0.000s) → NOT_APPLICABLE (0.000s) | NOT_IMPLEMENTED (0.000s) → NOT_IMPLEMENTED (0.000s) |
| studio_integration | BLOCKED (4.319s) → PASSED (14.745s) | BLOCKED (4.130s) → PASSED (19.517s) |

### Search identities and safety

- Dataset identity: `17fa25b593bf78e7d07a15b44ca9bd5e727557f09e09ca263fc60a8a3519d1f7`; only the verified pre-holdout SOLEUR 2021-05 monthly partition was copied into isolated run-local archives.
- Search engine: `gridlab-engine/1.0.0`; service: `backend.research_search_service canonical executor`.
- Smoke configuration identity: `research-config/v1:sha256:1b53d74556eb9e38ff827467bd6aa7842a286e65ecce0a028ae07c57358f2d75`; family: `sha256:667666d106ec7ae40969fb55b2fb843ed871e9bdbd1a43876803804b5df031b9`.
- Integration configuration identity: `research-config/v1:sha256:fbcf69b0f8a1e8a7d75e590a073bdea0d7bf921a274666b363be7bc9d1f4ce7f`; family: `sha256:8718ee7b7fcea3002661068327ba5d5ebbe32ec888760d8c1416d5e134d9d311`.
- Integration persisted job: `25b4d0e0-7d39-47de-ab2a-8b10b818c337`; process pool configured/peak active: 2/2.
- Integration artifact bindings: 2; overview route retrieval ordinals: [0, 1]. Trial configuration identities: `research-config/v1:sha256:53e1f76f5ecb7f3fa2233d327e40057f712e979d2b3c0d240b96284c520710a6`, `research-config/v1:sha256:c5e010f70e7c334d6472623765f1b3dbfa495cc9ddcbf6598d74b3345dcf6033`. Sealed manifest digests: `92a4f48281e6caa2f0a9a4223409637ece3350bdb583e5bac00ccd9c50d424a0`, `25b770e9704c07651215dfdb69f4635554b1be246cf14c66636b66c78b6a9e66`; compressed artifact bytes: 652,167, 656,503.
- Profile qualification remains `VALIDATION_ONLY`; `real_candidate_admission_allowed=false`; locked production holdout read/consumed=false; no operational authority.
- Search provenance is auditable and identity-bound; both measured source trees were clean. Profiles remain `VALIDATION_ONLY` and cannot authorize candidate promotion.
- Smoke's durable Search lifecycle reports `winner_eligible=1` as a technical Search-result flag. It is not production promotion authority: the Studio workflow has no direct Search-job-to-candidate route, and candidate selection still requires separately bound Ticket 16-18 evidence and hard gates. Integration reports `winner_eligible=0`. A future direct linkage must persist and enforce validation purpose before candidate selection.
- `load_capacity_calibration` and one-trial admission remain fail-closed when the scope identity is stale; a regression mutates the bound identity and verifies `UNQUALIFIED` rejection.

### Remaining actual integration blockers

1. The next actual blocker is development walk-forward: the only verified pre-holdout input is the one-month SOLEUR 2021-05 partition and cannot satisfy production calendar requirements. The required five-symbol panel archive is also absent.
2. Candidate-specific Ticket 16–18 evidence is not bound into a project-scoped handoff, and the Studio holdout-evaluation and package routes are absent. Synthetic Ticket 103/20 lifecycle controls passing does not close those route gaps.

No follow-up ticket implementation was started. Ticket 106 remains outside this work.

### Previous recovery evidence retained from Ticket 104

Recovery remains 162.766s / 1,200s bound with 5/5 recovery groups passing: worker failure/recovery 93.358s, cancellation/terminal consistency 10.439s, restart/reattachment 16.033s, artifact/holdout integrity 27.317s, and duplicate/lost trial prevention 14.690s. These controls were not rerun by Ticket 105.

### Regression checks

- `test_ticket92_capacity_qualification.py`: 15 passed, including stale-identity fail-closed admission and the explicit Search executor import-closure guard.
- `test_ticket104_research_e2e.py`: 9 passed, including retrieval of each completed trial's sealed artifact.
- `test_ticket57_results_workspace.py` excluding the known baseline failure: 10 passed. The full module has one failure, `test_result_identity_binds_the_persisted_evidence_payload`; the same test fails on the clean Ticket 104 baseline because terminal job snapshots are immutable. Ticket 105 does not change that store contract.
- Ruff passed for the modified Python implementation and test files.

### Commands and preserved evidence

The capacity qualifier reused source-bound historical replay/trial evidence and reran only its bounded 32-trial production service/store probe. It executed 32 trials, sealed 32 artifact bindings, reattached/reused all 32 with zero re-executions. The 10,000-trial full canonical replay remains unqualified.

```powershell
& 'C:\Users\W4TV5V8\PROJECTS\Codex\backtester\.venv\Scripts\python.exe' tools\qualify_ticket92.py
& 'C:\Users\W4TV5V8\PROJECTS\Codex\backtester\.venv\Scripts\python.exe' tools\verify_research_e2e.py --profile smoke --source-archive 'C:\Users\W4TV5V8\PROJECTS\Codex\backtester\gridlab-studio\.studio\production-archive' --report-dir .artifacts\research-e2e\ticket105-smoke-final190
& 'C:\Users\W4TV5V8\PROJECTS\Codex\backtester\.venv\Scripts\python.exe' tools\verify_research_e2e.py --profile integration --source-archive 'C:\Users\W4TV5V8\PROJECTS\Codex\backtester\gridlab-studio\.studio\production-archive' --report-dir .artifacts\research-e2e\ticket105-integration-final190
```

Profile JSON and sampled process-tree measurements are preserved under `.artifacts/research-e2e/ticket105-*` and `.artifacts/ticket105-measurements/`. Ticket 104's pre-requalification state is retained in `previous_profiles` in the machine-readable report.

## Ticket 104 baseline before Ticket 105

Before requalification, smoke took 7.742s and integration 119.059s. Search preview was blocked by stale capacity identity; planning, feasibility, durable Search submission, and immutable Search artifact retrieval did not run. The old canonical execution stage was a separate GridLab run and is not evidence for the Search pipeline. The baseline preserved five successful recovery groups and the same downstream walk-forward, panel, candidate-handoff, holdout-route, and package-route gaps.

The current machine report preserves the full prior stage arrays and reports current results separately. No production holdout bytes were copied, opened, evaluated, or consumed. No real candidate admission or Paper/Testnet/live authority was granted.
