# Ticket 104 — Research pipeline validation and readiness

**Updated:** 2026-12-01

**Integration base:** `codex/regime-aware-research-studio-migration`

**Ticket 105 branch:** `codex/ticket-105-requalify-bounded-search-capacity`

**Qualification:** `VALIDATION_ONLY`

## Current verdict after Ticket 105

Bounded Search capacity is requalified as **BOUNDED** for the measured source, dependencies, and workstation. The one-trial smoke and two-configuration integration profile were admitted by the unchanged production capacity boundary and executed through the durable Research Search service. Search artifacts were sealed, persisted, and retrieved. Both profile runs remain permanently `VALIDATION_ONLY`; candidate promotion remains blocked.

The integration command exits `1` because later walk-forward, panel, candidate, holdout, and package stages remain blocked or unimplemented. Its Search stages and bounded integration controls passed with no Search failure. No production holdout was read, no large-scale campaign was started, and no production limit or financial threshold changed.

## Capacity identity and admission findings

- Capacity report identity: `sha256:0a8fc517c946220f8524d866620f4a0218012d00a3f91e9b29b603defb681d9b`; completion: `2026-12-01T01:54:01.172244+01:00`.
- Source revision: `fc6f6db35915538bf027c6236a712ec547cc4b7f`; capacity source status: `clean`.
- Search implementation identity: `sha256:7f409c1c7bbdae16ae34a2dd7142ec7e18b5bdbbe9376c5aec6a53145060477f`.
- Dependency identity: `sha256:6de9f27afd4830b1cc03ce9a3072db00b5b17df1e86fccd88c5e6f57fff534b5` (`uv.lock` only).
- Workstation identity: `sha256:6e58472ffe0d3d365dcd3c38f6ad45e6f1005b062e8701f3b22c5e28e07290df`; matches the prior capacity evidence.
- Workload identity: `sha256:8d5108f70a6e0a5f8156224257d2e9597c845b29465194795f8a0b2f98a605c3`; decision: **BOUNDED**.
- Requalification duration: 12.735s; aggregate process-tree peak working set 186,281,984 B; temporary storage peak 1,667,072 B.

The predecessor evidence was stale for the current Search source revision and dependency identity. Ticket 104 changed five Search execution/admission files: `backend/app.py`, `research_search_parallel.py`, `research_search_service.py`, `schemas.py`, and `studio_runs.py`; workstation identity was unchanged. The earlier dependency identity included frontend lockfiles and used a broader dependency set; current admission uses `uv.lock`. Source text line endings are normalized. Documentation, frontend source and locks, and test files do not participate in the declared Search source identity.

Ticket 105 review found two omissions in sequence. The first scope omitted the actual Search worker and local executor imports; v3 added a 70-entry closure including `backend/gridlab_runs.py`, GridLab dependencies, and Results navigation. A final standards pass then found that Python executes parent package initializers; v3 did not include these. The final identity is schema v4 with 88 explicit entries, including `gridlab/__init__.py`, engine/core/api/strategy/research package initializers, and their imported modules. `test_search_executor_import_closure_is_capacity_scoped` now enqueues every parent package and rejects untracked/dynamic imports. Any source change within this closure invalidates evidence at whole-file granularity, including an unrelated hunk in mixed modules such as `app.py` or `schemas.py`. `uv.lock` includes development dependencies, so a test-only package version change can also requalify. These are confirmed conservative invalidation cases; the final refresh took 12.735s because historical measurements were reused. If refresh cost grows, split capacity-critical code into smaller modules rather than weakening identity verification.
Capacity admission binds implementation/dependency/workload/data/Search/build/workstation/report identities and checks demand inputs (mode, bars, requested/replayable/projected trial counts, raw combinations, finalists, and estimated storage). Search execution separately binds the engine/build provenance, project configuration, dataset/range, benchmark, normalized search family, deterministic policy, and seed. The exact per-trial execution identity is not a calibration key; it remains checked by the authoritative Search execution and artifact/provenance path.

One-trial admission uses the same BOUNDED calibration/report as larger declared workloads; there is no separate lightweight validation admission class. The existing production admission decision does admit the strictly bounded one-trial plan after checking its actual demand. No bypass or relaxed limit was added. Full 10,000-trial canonical replay remains `UNQUALIFIED`.

## Current smoke and integration measurements

| Profile | Measured outer wall | Target | Cold Search startup | Canonical Search stage | Artifact materialization | Trial accounting | Run storage | Peak process-tree memory | Peak temp storage |
| --- | ---: | ---: | ---: | ---: | ---: | --- | ---: | ---: | ---: |
| smoke | 13.474s | <60s | 3.358s | 6.990s | 0.134s | 1/1/1/1 (requested/planned/executed/completed) | 1,693,807 B | 653,324,288 B | 0 B |
| integration | 125.133s | <300s | 4.190s | 10.737s | 0.131s | 2/2/2/2 (requested/planned/executed/completed) | 2,426,415 B | 1,440,432,128 B | 4,428,538 B |

The smoke profile used 13.474s of its 60s budget (46.526s headroom). Integration used 125.133s of its 300s budget (174.867s headroom). The final Ticket 76 process-parallel control passed in 88.157s under its 190s bound (101.843s headroom). The 190s bound remains because an earlier isolated run took 165.392s; the current rerun was faster at 88.157s. The integration target has ample measured headroom; the control bound reflects observed run-to-run variance and should be remeasured if its scope changes.

| Integration control | Result | Time | Scope |
| --- | --- | ---: | --- |
| Ticket 76 process-parallel worker contract | PASSED | 88.157s / 190s | Contract suite, separate from the admitted two-configuration Search family |
| Candidate evidence and hard-gate controls | PASSED | 13.547s | Synthetic/development controls only |
| Atomic holdout/package lifecycle controls | PASSED | 4.697s | Synthetic contract inputs; no production holdout read |
| Studio holdout/package route inventory | BLOCKED | Not measured | Project-scoped routes remain absent |


Cold Search startup was 3.358s (smoke) and 4.190s (integration). Actual Search stage wall was 6.990s and 10.737s. The smoke trial worker/end-to-end times were 3.333s/3.433s; canonical replay was 1.482s and artifact encoding 0.321s. Integration ran distinct `grid.levels` 8 and 10 configurations: worker times 6.632s and 3.456s, end-to-end times 6.731s and 3.543s, canonical replay 4.683s and 1.429s, artifact encoding 0.311s and 0.308s. These per-trial durations overlap in the process-parallel profile and are not serial throughput estimates.

The production Search planner validated the parameter domain, produced a two-trial family, executed static feasibility and configuration-identity deduplication (two unique configurations, zero duplicates/rejections), admitted durable submission, and ran process workers. Each profile persisted terminal accounting; Search job state was `COMPLETED`. Smoke configured 2 workers and observed active high-water 1; integration configured 2 and observed high-water 2. Both integration trial artifacts are sealed, durably bound, and retrieved through the lazy overview API at ordinals [0, 1].

### Prior-to-current stage comparison

Statuses and stage durations below compare Ticket 104's original runs with the Ticket 105 reruns. `NOT_APPLICABLE` is profile scope, not a pass.

| Stage | Smoke before → after | Integration before → after |
| --- | --- | --- |
| project | PASSED (0.025s) → PASSED (0.034s) | PASSED (0.030s) → PASSED (0.032s) |
| dataset | PASSED (0.168s) → PASSED (0.747s) | PASSED (0.161s) → PASSED (0.752s) |
| separation | PASSED (0.003s) → PASSED (0.002s) | PASSED (0.002s) → PASSED (0.002s) |
| configuration | PASSED (0.648s) → PASSED (0.033s) | PASSED (0.554s) → PASSED (0.036s) |
| benchmark | PASSED (0.440s) → PASSED (0.421s) | PASSED (0.401s) → PASSED (0.414s) |
| planning | BLOCKED (0.630s) → PASSED (0.430s) | BLOCKED (0.575s) → PASSED (0.445s) |
| feasibility | BLOCKED (0.000s) → PASSED (0.000s) | BLOCKED (0.000s) → PASSED (0.000s) |
| durable_submission | BLOCKED (0.000s) → PASSED (0.472s) | BLOCKED (0.000s) → PASSED (0.456s) |
| canonical_execution | PASSED (2.310s) → PASSED (6.990s) | PASSED (2.318s) → PASSED (10.737s) |
| progress | PASSED (0.000s) → PASSED (0.000s) | PASSED (0.000s) → PASSED (0.000s) |
| artifacts | BLOCKED (0.000s) → PASSED (0.134s) | BLOCKED (0.000s) → PASSED (0.131s) |
| walk_forward | NOT_APPLICABLE (0.000s) → NOT_APPLICABLE (0.000s) | BLOCKED (0.000s) → BLOCKED (0.000s) |
| panel_robustness | NOT_APPLICABLE (0.000s) → NOT_APPLICABLE (0.000s) | BLOCKED (0.000s) → BLOCKED (0.000s) |
| evidence_binding | NOT_APPLICABLE (0.000s) → NOT_APPLICABLE (0.000s) | BLOCKED (0.000s) → BLOCKED (0.000s) |
| candidate_selection | NOT_APPLICABLE (0.000s) → NOT_APPLICABLE (0.000s) | BLOCKED (0.000s) → BLOCKED (0.000s) |
| candidate_freeze | NOT_APPLICABLE (0.000s) → NOT_APPLICABLE (0.000s) | BLOCKED (0.000s) → BLOCKED (0.000s) |
| holdout_consumption | NOT_APPLICABLE (0.000s) → NOT_APPLICABLE (0.000s) | BLOCKED (0.000s) → BLOCKED (0.000s) |
| holdout_replay | NOT_APPLICABLE (0.000s) → NOT_APPLICABLE (0.000s) | BLOCKED (0.000s) → BLOCKED (0.000s) |
| package | NOT_APPLICABLE (0.000s) → NOT_APPLICABLE (0.000s) | NOT_IMPLEMENTED (0.000s) → NOT_IMPLEMENTED (0.000s) |
| studio_integration | BLOCKED (4.319s) → PASSED (9.365s) | BLOCKED (4.130s) → PASSED (13.113s) |

### Search identities and safety

- Dataset identity: `17fa25b593bf78e7d07a15b44ca9bd5e727557f09e09ca263fc60a8a3519d1f7`; only the verified pre-holdout SOLEUR 2021-05 monthly partition was copied into isolated run-local archives.
- Search engine: `gridlab-engine/1.0.0`; service: `backend.research_search_service canonical executor`.
- Smoke configuration identity: `research-config/v1:sha256:d88c92e4e4a3ad73e8e7c8bb59e97fcfd666eb635bdeb1bc465c57110e9fe950`; family: `sha256:c8187d70e8800dc97c7d8c4c12357f3f9e0de1cc90584b6aca0838673162d609`.
- Integration configuration identity: `research-config/v1:sha256:9484132ad5c5b40feb83d3ae2665c448902cd15ecdd3ddb329b7fdb59b016816`; family: `sha256:7ab551b8684b9423406e2aaed0ece7a254c9bda903836da2e9d20b5d91a4c09a`.
- Integration persisted job: `00b5e6ae-5082-4552-b710-fd839d305779`; process pool configured/peak active: 2/2.
- Integration artifact bindings: 2; overview route retrieval ordinals: [0, 1]. Trial configuration identities: `research-config/v1:sha256:2af443e2143c6bb79c63e6f917995ca90c7ecaefdb9a9f25dc7e1861f32e0b77`, `research-config/v1:sha256:832900fae2b733eab71b74147544b67918d6e11e6f3315d636d7de1846de0ee5`. Sealed manifest digests: `b598bdef0bd5a03a095bcf12c8fd4adaa0585d50ebd2771d15d419a95e8bba58`, `2d775a8a566afa3826b956c2eeee2cb885fd85356f92c6b161be3283fbdf8fdc`; compressed artifact bytes: 652,175, 656,515.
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
