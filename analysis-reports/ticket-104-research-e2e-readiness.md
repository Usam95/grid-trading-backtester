# Ticket 104 — Research pipeline validation and readiness

**Updated:** 2026-12-01

**Integration base:** `codex/regime-aware-research-studio-migration`

**Ticket 105 branch:** `codex/ticket-105-requalify-bounded-search-capacity`

**Qualification:** `VALIDATION_ONLY`

## Current verdict after Ticket 105

Bounded Search capacity is requalified as **BOUNDED** for the measured source, dependencies, and workstation. The one-trial smoke and two-configuration integration profile were admitted by the unchanged production capacity boundary and executed through the durable Research Search service. Search artifacts were sealed, persisted, and retrieved. Both profile runs remain permanently `VALIDATION_ONLY`; candidate promotion remains blocked.

The integration command exits `1` because later walk-forward, panel, candidate, holdout, and package stages remain blocked or unimplemented. Its Search stages and bounded integration controls passed with no Search failure. No production holdout was read, no large-scale campaign was started, and no production limit or financial threshold changed.

## Capacity identity and admission findings

- Capacity report identity: `sha256:bd8bba0f886beea6b214ff00733ca4bdbf1a512f56b6abfff23be67ada29d6b2`; completion: `2026-12-01T02:16:58.831870+01:00`.
- Source revision: `fb1f969b62451c2d7b556f3313643dfa0883109c`; capacity source status: `clean`.
- Search implementation identity: `sha256:1364bbb999f6a77001481dfb9823a8b85193c9c1592206e3531fd5a56e69cd28`.
- Dependency identity: `sha256:6de9f27afd4830b1cc03ce9a3072db00b5b17df1e86fccd88c5e6f57fff534b5` (`uv.lock` only).
- Workstation identity: `sha256:6e58472ffe0d3d365dcd3c38f6ad45e6f1005b062e8701f3b22c5e28e07290df`; matches the prior capacity evidence.
- Workload identity: `sha256:8d5108f70a6e0a5f8156224257d2e9597c845b29465194795f8a0b2f98a605c3`; decision: **BOUNDED**.
- Requalification duration: 13.402s; aggregate process-tree peak working set 201,621,504 B; temporary storage peak 1,516,432 B.

The predecessor evidence was stale for the current Search source revision and dependency identity. Ticket 104 changed five Search execution/admission files: `backend/app.py`, `research_search_parallel.py`, `research_search_service.py`, `schemas.py`, and `studio_runs.py`; workstation identity was unchanged. The earlier dependency identity included frontend lockfiles and used a broader dependency set; current admission uses `uv.lock`. Source text line endings are normalized. Documentation, frontend source and locks, and test files do not participate in the declared Search source identity.

Ticket 105 found three sequential identity-closure omissions. The first scope missed the executed Search worker and local executor imports; v3 added the worker and GridLab run adapter. v3 still omitted Python parent package initializers, so v4 expanded to 88 files. Final review found the closure test also missed resolvable local submodules written as `from package import submodule`; v5 handles those aliases and binds 94 files, including `backend/service.py`, `gridlab/api/canonical_translation.py`, and the imported research modules. `studio_analysis` imports the broad `backend.service` module, whose top-level imports pull additional GridLab research dependencies into the Search closure. The closure test now traverses direct imports, parent initializers, and resolvable package aliases, and rejects untracked/dynamic imports. Documentation, frontend source/locks, tests, and reports are outside Search source identity, so changes confined there do not force requalification. A change to any scoped file invalidates its whole-file digest, including unrelated hunks in mixed modules such as `app.py`, `schemas.py`, `service.py`, or `panel_robustness.py`; `uv.lock` also includes development dependencies, so changing a test-only package version requalifies. These conservative invalidations are confirmed. Refresh took 13.402s because historical capacity measurements were reused and only the bounded 32-trial Search/store probe was repeated. That cost does not require an architecture change for this bounded use. If it becomes material, split Search-required logic from broad service modules and maintain a backend runtime dependency lock; do not weaken identity verification.
Capacity admission binds implementation/dependency/workload/data/Search/build/workstation/report identities and checks demand inputs (mode, bars, requested/replayable/projected trial counts, raw combinations, finalists, and estimated storage). Search execution separately binds the engine/build provenance, project configuration, dataset/range, benchmark, normalized search family, deterministic policy, and seed. The exact per-trial execution identity is not a calibration key; it remains checked by the authoritative Search execution and artifact/provenance path.

One-trial admission uses the same BOUNDED calibration/report as larger declared workloads; there is no separate lightweight validation admission class. The existing production admission decision does admit the strictly bounded one-trial plan after checking its actual demand. No bypass or relaxed limit was added. Full 10,000-trial canonical replay remains `UNQUALIFIED`.

## Current smoke and integration measurements

| Profile | Measured outer wall | Target | Cold Search startup | Canonical Search stage | Artifact materialization | Trial accounting | Run storage | Peak process-tree memory | Peak temp storage |
| --- | ---: | ---: | ---: | ---: | ---: | --- | ---: | ---: | ---: |
| smoke | 13.272s | <60s | 3.106s | 7.015s | 0.060s | 1/1/1/1 (requested/planned/executed/completed) | 1,693,815 B | 652,247,040 B | 0 B |
| integration | 162.737s | <300s | 4.334s | 12.225s | 0.160s | 2/2/2/2 (requested/planned/executed/completed) | 2,422,321 B | 1,453,293,568 B | 4,428,538 B |

The smoke profile used 13.272s of its 60s budget (46.728s headroom). Integration used 162.737s of its 300s budget (137.263s headroom). The final Ticket 76 process-parallel control passed in 117.796s under its 190s bound (72.204s headroom). The 190s bound remains grounded by an earlier isolated 165.392s run; this rerun also passed under the bound. Integration remains within its 300s target, with run-to-run variation captured by the conservative control limit.

| Integration control | Result | Time | Scope |
| --- | --- | ---: | --- |
| Ticket 76 process-parallel worker contract | PASSED | 117.796s / 190s | Contract suite, separate from the admitted two-configuration Search family |
| Candidate evidence and hard-gate controls | PASSED | 19.727s | Synthetic/development controls only |
| Atomic holdout/package lifecycle controls | PASSED | 5.125s | Synthetic contract inputs; no production holdout read |
| Studio holdout/package route inventory | BLOCKED | Not measured | Project-scoped routes remain absent |


Cold Search startup was 3.106s (smoke) and 4.334s (integration). Actual Search stage wall was 7.015s and 12.225s. The smoke trial worker/end-to-end times were 3.388s/3.557s; canonical replay was 1.427s and artifact encoding 0.329s. Integration ran distinct `grid.levels` 8 and 10 configurations: worker times 4.020s and 8.036s, end-to-end times 4.167s and 8.160s, canonical replay 1.426s and 5.549s, artifact encoding 0.739s and 0.362s. These per-trial durations overlap in the process-parallel profile and are not serial throughput estimates.

The production Search planner validated the parameter domain, produced a two-trial family, executed static feasibility and configuration-identity deduplication (two unique configuration identities; 0 duplicates, 0 invalid, and 0 rejected trials), admitted durable submission, and ran process workers. Each profile persisted terminal accounting; Search job state was `COMPLETED`. Smoke configured 2 workers and observed active high-water 1; integration configured 2 and observed high-water 2. Both integration trial artifacts are sealed, durably bound, and retrieved through the lazy overview API at ordinals [0, 1].

### Prior-to-current stage comparison

Statuses and stage durations below compare Ticket 104's original runs with the Ticket 105 reruns. `NOT_APPLICABLE` is profile scope, not a pass.

| Stage | Smoke before → after | Integration before → after |
| --- | --- | --- |
| project | PASSED (0.025s) → PASSED (0.027s) | PASSED (0.030s) → PASSED (0.027s) |
| dataset | PASSED (0.168s) → PASSED (0.757s) | PASSED (0.161s) → PASSED (0.168s) |
| separation | PASSED (0.003s) → PASSED (0.003s) | PASSED (0.002s) → PASSED (0.003s) |
| configuration | PASSED (0.648s) → PASSED (0.028s) | PASSED (0.554s) → PASSED (0.551s) |
| benchmark | PASSED (0.440s) → PASSED (0.416s) | PASSED (0.401s) → PASSED (0.403s) |
| planning | BLOCKED (0.630s) → PASSED (0.425s) | BLOCKED (0.575s) → PASSED (0.505s) |
| feasibility | BLOCKED (0.000s) → PASSED (0.000s) | BLOCKED (0.000s) → PASSED (0.000s) |
| durable_submission | BLOCKED (0.000s) → PASSED (0.439s) | BLOCKED (0.000s) → PASSED (0.441s) |
| canonical_execution | PASSED (2.310s) → PASSED (7.015s) | PASSED (2.318s) → PASSED (12.225s) |
| progress | PASSED (0.000s) → PASSED (0.000s) | PASSED (0.000s) → PASSED (0.000s) |
| artifacts | BLOCKED (0.000s) → PASSED (0.060s) | BLOCKED (0.000s) → PASSED (0.160s) |
| walk_forward | NOT_APPLICABLE (0.000s) → NOT_APPLICABLE (0.000s) | BLOCKED (0.000s) → BLOCKED (0.000s) |
| panel_robustness | NOT_APPLICABLE (0.000s) → NOT_APPLICABLE (0.000s) | BLOCKED (0.000s) → BLOCKED (0.000s) |
| evidence_binding | NOT_APPLICABLE (0.000s) → NOT_APPLICABLE (0.000s) | BLOCKED (0.000s) → BLOCKED (0.000s) |
| candidate_selection | NOT_APPLICABLE (0.000s) → NOT_APPLICABLE (0.000s) | BLOCKED (0.000s) → BLOCKED (0.000s) |
| candidate_freeze | NOT_APPLICABLE (0.000s) → NOT_APPLICABLE (0.000s) | BLOCKED (0.000s) → BLOCKED (0.000s) |
| holdout_consumption | NOT_APPLICABLE (0.000s) → NOT_APPLICABLE (0.000s) | BLOCKED (0.000s) → BLOCKED (0.000s) |
| holdout_replay | NOT_APPLICABLE (0.000s) → NOT_APPLICABLE (0.000s) | BLOCKED (0.000s) → BLOCKED (0.000s) |
| package | NOT_APPLICABLE (0.000s) → NOT_APPLICABLE (0.000s) | NOT_IMPLEMENTED (0.000s) → NOT_IMPLEMENTED (0.000s) |
| studio_integration | BLOCKED (4.319s) → PASSED (9.272s) | BLOCKED (4.130s) → PASSED (14.608s) |

### Search identities and safety

- Dataset identity: `17fa25b593bf78e7d07a15b44ca9bd5e727557f09e09ca263fc60a8a3519d1f7`; only the verified pre-holdout SOLEUR 2021-05 monthly partition was copied into isolated run-local archives.
- Search engine: `gridlab-engine/1.0.0`; service: `backend.research_search_service canonical executor`.
- Smoke configuration identity: `research-config/v1:sha256:d5409cd9e82fcf3b3372c8f955b88b9aa69578d9a6dcdd2181ebcdff2b2b97a7`; family: `sha256:6d37a8ff2e6360a1bb114a2367a7af59a0b960a8f97767d69b50712f357c9423`.
- Integration configuration identity: `research-config/v1:sha256:8414dfa0f2a1d5327d785c682010bf9dac64d03aa034f0726e983e285b527ac6`; family: `sha256:6ce3899e558995521abdf93ccdafa3afed6c04905165d72f12082f9333f51813`.
- Integration persisted job: `49900688-58f5-421d-92a1-e1799e49424a`; process pool configured/peak active: 2/2.
- Integration artifact bindings: 2; overview route retrieval ordinals: [0, 1]. Trial configuration identities: `research-config/v1:sha256:007d2a5f4d6647af62d1ca46a7c38fca4f658f276823bb810a03c9fd3f1b2cfe`, `research-config/v1:sha256:27727c34ac80cd75537c721edf0ff3d32f16707f95ab80ec96dd584bcfa874ac`. Sealed manifest digests: `41ceb5a563cab3e6c72552b8741f0b036b5711b321bca82319103836737bbe6d`, `7d5ac970fa18899591277291bcc1162f1900b166acfb715910976f79fb3abfa4`; compressed artifact bytes: 652,176, 656,515.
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
& 'C:\Users\W4TV5V8\PROJECTS\Codex\backtester\.venv\Scripts\python.exe' tools\verify_research_e2e.py --profile smoke --source-archive 'C:\Users\W4TV5V8\PROJECTS\Codex\backtester\gridlab-studio\.studio\production-archive' --report-dir .artifacts\research-e2e\ticket105-smoke-capacity-v5-clean
& 'C:\Users\W4TV5V8\PROJECTS\Codex\backtester\.venv\Scripts\python.exe' tools\verify_research_e2e.py --profile integration --source-archive 'C:\Users\W4TV5V8\PROJECTS\Codex\backtester\gridlab-studio\.studio\production-archive' --report-dir .artifacts\research-e2e\ticket105-integration-capacity-v5-clean
```

Profile JSON and sampled process-tree measurements are preserved under `.artifacts/research-e2e/ticket105-*` and `.artifacts/ticket105-measurements/`. Ticket 104's pre-requalification state is retained in `previous_profiles` in the machine-readable report.

## Ticket 104 baseline before Ticket 105

Before requalification, smoke took 7.742s and integration 119.059s. Search preview was blocked by stale capacity identity; planning, feasibility, durable Search submission, and immutable Search artifact retrieval did not run. The old canonical execution stage was a separate GridLab run and is not evidence for the Search pipeline. The baseline preserved five successful recovery groups and the same downstream walk-forward, panel, candidate-handoff, holdout-route, and package-route gaps.

The current machine report preserves the full prior stage arrays and reports current results separately. No production holdout bytes were copied, opened, evaluated, or consumed. No real candidate admission or Paper/Testnet/live authority was granted.
