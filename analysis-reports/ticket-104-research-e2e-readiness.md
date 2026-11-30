# Ticket 104 — Research pipeline validation and readiness

**Updated:** 2026-12-01

**Integration base:** `codex/regime-aware-research-studio-migration`

**Ticket 105 branch:** `codex/ticket-105-requalify-bounded-search-capacity`

**Qualification:** `VALIDATION_ONLY`

## Current verdict after Ticket 105

Bounded Search capacity is requalified as **BOUNDED** for the measured source, dependencies, and workstation. The one-trial smoke and two-configuration integration profile were admitted by the unchanged production capacity boundary and executed through the durable Research Search service. Search artifacts were sealed, persisted, and retrieved. Both profile runs remain permanently `VALIDATION_ONLY`; candidate promotion remains blocked.

The integration command exits `1` because later walk-forward, panel, candidate, holdout, and package stages remain blocked or unimplemented. Its Search stages and bounded integration controls passed with no Search failure. No production holdout was read, no large-scale campaign was started, and no production limit or financial threshold changed.

## Capacity identity and admission findings

- Capacity report identity: `sha256:23fcc1ac4b624e97be6a3b30715b9117a1d2da97f3d2419e0469177e996461ff`; completion: `2026-12-01T00:14:48.912530+01:00`.
- Source revision: `44285bdab58fc7632ff691db945e1acfff1da598`; capacity source status: `clean`.
- Search implementation identity: `sha256:cc209f58c90844374cd2262b2eb08a9e5ef514b94f65d47d230e9d6b45f3234e`.
- Dependency identity: `sha256:6de9f27afd4830b1cc03ce9a3072db00b5b17df1e86fccd88c5e6f57fff534b5` (`uv.lock` only).
- Workstation identity: `sha256:6e58472ffe0d3d365dcd3c38f6ad45e6f1005b062e8701f3b22c5e28e07290df`; matches the prior capacity evidence.
- Workload identity: `sha256:8d5108f70a6e0a5f8156224257d2e9597c845b29465194795f8a0b2f98a605c3`; decision: **BOUNDED**.
- Requalification duration: 17.072s; aggregate process-tree peak working set 188,923,904 B; temporary storage peak 1,662,976 B.

The prior evidence became invalid because Ticket 104 changed five files in the declared Search execution/admission source scope: `backend/app.py`, `research_search_parallel.py`, `research_search_service.py`, `schemas.py`, and `studio_runs.py`. The workstation identity did not change. The old source digest also hashed raw text bytes, so equivalent CRLF/LF checkouts could cause false invalidation; the new digest normalizes line endings. The previous dependency identity included two unrelated frontend lockfiles; the new identity uses `uv.lock` only. Documentation, frontend source, frontend lockfiles, and test files do not participate in the Search source scope.

The exact source scope is `research_capacity.py`, `research_search.py`, `research_search_service.py`, `research_search_parallel.py`, `research_cache.py`, `research_artifacts.py`, `research_identity.py`, `studio_runs.py`, `schemas.py`, `app.py`, `gridlab/engine/compiled.py`, and `gridlab/canonical/*.py`. Any change within one listed file invalidates the source digest, including an unrelated hunk in a mixed module such as `app.py` or `schemas.py`; the source identity is conservative at whole-file granularity. `uv.lock` includes development dependencies, so a test-only package version change can also requalify. This is a confirmed false-positive mechanism, though Ticket 105's refresh took 17.072 seconds because the expensive historical measurements were reused. If that cost grows, isolate capacity-critical contracts into a small module and derive an exact backend runtime dependency closure; do not weaken the fail-closed identity check.
Capacity admission binds implementation/dependency/workload/data/Search/build/workstation/report identities and checks demand inputs (mode, bars, requested/replayable/projected trial counts, raw combinations, finalists, and estimated storage). Search execution separately binds the engine/build provenance, project configuration, dataset/range, benchmark, normalized search family, deterministic policy, and seed. The exact per-trial execution identity is not a calibration key; it remains checked by the authoritative Search execution and artifact/provenance path.

One-trial admission uses the same BOUNDED calibration/report as larger declared workloads; the architecture does not define a separate lightweight validation admission class. It does support strictly bounded one-trial execution through the normal production admission decision. No bypass or relaxed limit was added. The existing report still leaves 10,000 full canonical replays `UNQUALIFIED`.

## Current smoke and integration measurements

| Profile | Total profile | Target | Cold Search startup | Search job wait | Artifact retrieval | Trial accounting | Run storage | Peak process-tree memory | Peak temp storage |
| --- | ---: | ---: | ---: | ---: | ---: | --- | ---: | ---: | ---: |
| smoke | 21.303s | <60s | 5.732s | 11.223s | 0.120s | 1/1/1/1 (requested/planned/executed/completed) | 1,693,649 B | 636,960,768 B | 0 B |
| integration | 211.555s | <300s | 5.655s | 16.817s | 0.163s | 2/2/2/2 (requested/planned/executed/completed) | 2,405,567 B | 1,451,474,944 B | 4,428,683 B |

The smoke run completed in 21.303s against its <60s target. Integration completed its end-to-end profile in 211.555s against <300s (88.445s headroom). Instrumented outer wall times were 21.917s and 212.105s. Integration's embedded Ticket 76 process-parallel contract took 155.074s against its 160s sublimit, leaving about 4.9s margin; this is the tightest timing target and should be reassessed before raising it or broadening that control.

| Integration control | Result | Time | Scope |
| --- | --- | ---: | --- |
| Ticket 76 process-parallel worker contract | PASSED | 155.074s | Contract suite, separate from the admitted two-configuration Search family |
| Candidate evidence and hard-gate controls | PASSED | 23.676s | Synthetic/development controls only |
| Atomic holdout/package lifecycle controls | PASSED | 6.453s | Synthetic contract inputs; no production holdout read |
| Studio holdout/package route inventory | BLOCKED | Not measured | Project-scoped routes remain absent |


Cold Search startup was 5.732s (smoke) and 5.655s (integration). The first actual Search job took 11.223s and 16.817s respectively. Trial diagnostics report smoke worker-plus-receipt/seal time 5.508s, canonical replay 1.728s, and artifact encoding 0.622s. Integration ran two configurations (`grid.levels` 8 and 10); worker-plus-receipt/seal times were 6.257s and 11.374s in parallel, canonical replay durations 2.167s and 7.575s, and artifact encoding 0.612s and 0.553s. These per-trial wall times overlap in the process-parallel profile and are not serial throughput estimates.

The production Search planner validated the parameter domain, produced a two-trial family, executed static feasibility and configuration-identity deduplication (two unique configurations, zero duplicates/rejections), admitted durable submission, and ran actual process workers. Each profile persisted terminal accounting; Search job state was `COMPLETED`. The integration job configured 2 process workers with an observed high-water of 2. Both trial artifacts are sealed and durably bound; the runner retrieved the ordinal-0 artifact through the lazy overview API, while the ordinal-1 binding is verified from the durable store.

### Prior-to-current stage comparison

Statuses and stage durations below compare Ticket 104's original runs with the Ticket 105 reruns. `NOT_APPLICABLE` is profile scope, not a pass.

| Stage | Smoke before → after | Integration before → after |
| --- | --- | --- |
| project | PASSED (0.025s) → PASSED (0.056s) | PASSED (0.030s) → PASSED (0.051s) |
| dataset | PASSED (0.168s) → PASSED (0.693s) | PASSED (0.161s) → PASSED (0.659s) |
| separation | PASSED (0.003s) → PASSED (0.005s) | PASSED (0.002s) → PASSED (0.005s) |
| configuration | PASSED (0.648s) → PASSED (0.044s) | PASSED (0.554s) → PASSED (0.078s) |
| benchmark | PASSED (0.440s) → PASSED (0.821s) | PASSED (0.401s) → PASSED (0.814s) |
| planning | BLOCKED (0.630s) → PASSED (0.855s) | BLOCKED (0.575s) → PASSED (0.644s) |
| feasibility | BLOCKED (0.000s) → PASSED (0.000s) | BLOCKED (0.000s) → PASSED (0.000s) |
| durable_submission | BLOCKED (0.000s) → PASSED (0.954s) | BLOCKED (0.000s) → PASSED (0.716s) |
| canonical_execution | PASSED (2.310s) → PASSED (11.223s) | PASSED (2.318s) → PASSED (16.817s) |
| progress | PASSED (0.000s) → PASSED (0.000s) | PASSED (0.000s) → PASSED (0.000s) |
| artifacts | BLOCKED (0.000s) → PASSED (0.120s) | BLOCKED (0.000s) → PASSED (0.163s) |
| walk_forward | NOT_APPLICABLE (0.000s) → NOT_APPLICABLE (0.000s) | BLOCKED (0.000s) → BLOCKED (0.000s) |
| panel_robustness | NOT_APPLICABLE (0.000s) → NOT_APPLICABLE (0.000s) | BLOCKED (0.000s) → BLOCKED (0.000s) |
| evidence_binding | NOT_APPLICABLE (0.000s) → NOT_APPLICABLE (0.000s) | BLOCKED (0.000s) → BLOCKED (0.000s) |
| candidate_selection | NOT_APPLICABLE (0.000s) → NOT_APPLICABLE (0.000s) | BLOCKED (0.000s) → BLOCKED (0.000s) |
| candidate_freeze | NOT_APPLICABLE (0.000s) → NOT_APPLICABLE (0.000s) | BLOCKED (0.000s) → BLOCKED (0.000s) |
| holdout_consumption | NOT_APPLICABLE (0.000s) → NOT_APPLICABLE (0.000s) | BLOCKED (0.000s) → BLOCKED (0.000s) |
| holdout_replay | NOT_APPLICABLE (0.000s) → NOT_APPLICABLE (0.000s) | BLOCKED (0.000s) → BLOCKED (0.000s) |
| package | NOT_APPLICABLE (0.000s) → NOT_APPLICABLE (0.000s) | NOT_IMPLEMENTED (0.000s) → NOT_IMPLEMENTED (0.000s) |
| studio_integration | BLOCKED (4.319s) → PASSED (14.939s) | BLOCKED (4.130s) → PASSED (20.121s) |

### Search identities and safety

- Dataset identity: `17fa25b593bf78e7d07a15b44ca9bd5e727557f09e09ca263fc60a8a3519d1f7`; only the verified pre-holdout SOLEUR 2021-05 monthly partition was copied into isolated run-local archives.
- Search engine: `gridlab-engine/1.0.0`; service: `backend.research_search_service canonical executor`.
- Smoke configuration identity: `research-config/v1:sha256:2e6b96399e4a181a1dd3490e48c47f0f88cd76fade6a972396d033a257e40f62`; family: `sha256:4c0651d9bfceb2b7eb81e8bdb234b4c49f5cc10b327152290ca1cd9915b8b4a3`.
- Integration configuration identity: `research-config/v1:sha256:fd5ebf23706b1ee2c4751f4550ec4724ef23231095737119d512db5bfc18b11d`; family: `sha256:32defc57be7f722d11508cea2d13236edd840f072f15db12f889abc6d5736d4c`.
- Integration persisted job: `a10961b8-cbcf-4b40-b147-3379f3d25c7a`; process pool configured/peak active: 2/2.
- Integration artifact bindings: 2; overview route retrieval ordinals: [0]. Trial configuration identities: `research-config/v1:sha256:483e154ab32e01f93ccb1c7d55c761e99a9eb7aab0d25b8d91b7d3cc8ea59196`, `research-config/v1:sha256:e45c3e777523c57d3d25181bb2f8f97da158b87fe228f90b4b9787f94c5ed921`. Sealed manifest digests: `6d69db810c4f1b305fdd0c160f6b2b6d2077bfa53a87cb343050bf1d47b945c3`, `30fbe4a72c221ce5334ba9bd6da1a425374115d44823132fe841fb03d02f46be`; compressed artifact bytes: 652,179, 656,520.
- Profile qualification remains `VALIDATION_ONLY`; `real_candidate_admission_allowed=false`; locked production holdout read/consumed=false; no operational authority.
- Search provenance is auditable and identity-bound. The profile tree was dirty during execution, so portable candidate evidence remains withheld.
- `load_capacity_calibration` and one-trial admission remain fail-closed when the scope identity is stale; a regression mutates the bound identity and verifies `UNQUALIFIED` rejection.

### Remaining actual integration blockers

1. The single verified SOLEUR month cannot satisfy production walk-forward calendar requirements; the required five-symbol panel archive is also absent.
2. Candidate-specific Ticket 16–18 evidence is not bound into a project-scoped handoff, and the Studio holdout-evaluation and package routes are absent. Synthetic Ticket 103/20 lifecycle controls passing does not close those route gaps.

No follow-up ticket implementation was started. Ticket 106 remains outside this work.

### Previous recovery evidence retained from Ticket 104

Recovery remains 162.766s / 1,200s bound with 5/5 recovery groups passing: worker failure/recovery 93.358s, cancellation/terminal consistency 10.439s, restart/reattachment 16.033s, artifact/holdout integrity 27.317s, and duplicate/lost trial prevention 14.690s. These controls were not rerun by Ticket 105.

### Regression checks

- `test_ticket92_capacity_qualification.py`: 14 passed, including stale-identity fail-closed admission and source-scope tests.
- `test_ticket104_research_e2e.py`: 8 passed, including lazy sealed-overview artifact retrieval.
- `test_ticket57_results_workspace.py` excluding the known baseline failure: 10 passed. The full module has one failure, `test_result_identity_binds_the_persisted_evidence_payload`; the same test fails on the clean Ticket 104 baseline because terminal job snapshots are immutable. Ticket 105 does not change that store contract.
- Ruff passed for the modified Python implementation and test files.

### Commands and preserved evidence

The capacity qualifier reused source-bound historical replay/trial evidence and reran only its bounded 32-trial production service/store probe. It executed 32 trials, sealed 32 artifact bindings, reattached/reused all 32 with zero re-executions. The 10,000-trial full canonical replay remains unqualified.

```powershell
& 'C:\Users\W4TV5V8\PROJECTS\Codex\backtester\.venv\Scripts\python.exe' tools\qualify_ticket92.py
& 'C:\Users\W4TV5V8\PROJECTS\Codex\backtester\.venv\Scripts\python.exe' tools\verify_research_e2e.py --profile smoke --source-archive 'C:\Users\W4TV5V8\PROJECTS\Codex\backtester\gridlab-studio\.studio\production-archive' --report-dir .artifacts\research-e2e\ticket105-smoke-complete
& 'C:\Users\W4TV5V8\PROJECTS\Codex\backtester\.venv\Scripts\python.exe' tools\verify_research_e2e.py --profile integration --source-archive 'C:\Users\W4TV5V8\PROJECTS\Codex\backtester\gridlab-studio\.studio\production-archive' --report-dir .artifacts\research-e2e\ticket105-integration-final
```

Profile JSON and sampled process-tree measurements are preserved under `.artifacts/research-e2e/ticket105-*` and `.artifacts/ticket105-measurements/`. Ticket 104's pre-requalification state is retained in `previous_profiles` in the machine-readable report.

## Ticket 104 baseline before Ticket 105

Before requalification, smoke took 7.742s and integration 119.059s. Search preview was blocked by stale capacity identity; planning, feasibility, durable Search submission, and immutable Search artifact retrieval did not run. The old canonical execution stage was a separate GridLab run and is not evidence for the Search pipeline. The baseline preserved five successful recovery groups and the same downstream walk-forward, panel, candidate-handoff, holdout-route, and package-route gaps.

The current machine report preserves the full prior stage arrays and reports current results separately. No production holdout bytes were copied, opened, evaluated, or consumed. No real candidate admission or Paper/Testnet/live authority was granted.
