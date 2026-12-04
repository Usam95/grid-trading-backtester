# Research Studio V2 parity and retirement evidence

Status: **Historical inventory — Classic parity is no longer required**
Scope: Ticket 61 parity inventory for the Classic typed Studio and the separate
Research Studio V2 application. This is a source and test inventory, not a
claim that the two applications have been run side by side or produce equivalent
identities and evidence.

**Retirement update (2026-12-04):** Per the user's follow-up direction, the old
vanilla Studio, V2 historical-record compatibility screen, frontend route
adapters, and `/api/studio/legacy/*` read endpoints have been removed. Sections
below that describe those adapters record the state when this inventory was
written and are not current behavior. Old V1 bookmarks no longer resolve to a
historical record in V2. The Classic/V2 comparison fixtures and browser runners
were also removed after parity was waived; test references below describe the
historical audit run only.

The original Ticket 61 required parity for every accepted current Research capability,
including equivalent requests, identities, durable artifacts, gate outcomes,
and preserved deep links before the old paths are removed. A V2 component or a
test that exercises only V2 proves its presence, not parity with Classic. No
row below claims old/new behavioral parity has passed. The user has since
directed removal of the older GridLab interface without aligning V2 behavior or
contracts to Classic. The unresolved comparisons below are historical findings,
not cutover blockers; V2 must still meet its own requirements and verification.

One bounded seam has since been checked: the actual Classic and V2 dataset
analysis clients send the same typed request, and the shared backend route
produces stable analysis and identities for repeated requests over local
Parquet test candles. The paired integration test
`tests/integration/ticket-61-analysis-parity.spec.ts` also exercised both actual
clients against the same real API and a temporary synthetic Parquet archive;
their full analysis responses matched. This is not evidence of complete Data
parity or production archive behavior.
The actual Classic and V2 project clients also created, read, and updated the
same project through a real backend and temporary SQLite store in the isolated
Ticket 61 browser suite. This is a project persistence check, not proof of the
other rows.

Classic Experiments and V2 Search currently submit different request contracts
and dispatch different durable job families. A selected-configuration V2 run
may be analogous to a Classic single run, but a lossless mapping of frozen
inputs and equivalent execution/evidence has not been demonstrated. A captured
request comparison alone would not prove it. This row requires a documented
mapping and a behavioral comparison before the old workflow can be retired.

## Parity matrix

| Classic Research capability / accepted behavior | V2 destination and observed implementation | Backend contract / evidence in tree | Parity status and remaining proof |
| --- | --- | --- | --- |
| Research project selection, creation, and project-bound work | Projects landing and project workspace; project identity in hash routes | V2: `frontend-research-v2/src/components/ProjectsLanding.tsx`, `ProjectWorkspace.tsx`, `research/client.ts`; route/component tests: `src/App.test.tsx`, `src/routing.test.ts`; backend project contract: `tests/test_ticket52_research_projects.py`; cross-client persistence: `tests/integration/ticket-61-project-api-parity.spec.ts` | **PARTIAL.** Both clients used the same actual backend project and revision in temporary storage. Complete project-bound workflow and migration parity remain unverified. |
| Data catalog, dataset selection, descriptive analysis, strict replay range, and selection binding | **Data** workspace; selection and readiness come from backend responses; archive acquisition exposes cancellation | V2: `src/components/DataWorkspace.tsx`, `src/research/client.ts`; tests: `src/components/DataWorkspace.test.tsx`; backend: `tests/test_ticket53_data_project_binding.py`, `tests/test_ticket40_dataset_analysis.py`, `tests/test_ticket41_experiments_jobs.py` | **NOT PROVEN.** V2 has a typed path to the Shared Studio archive and dataset contracts. Identical Classic/V2 requests, dataset/range identities, analysis findings, cancellation outcomes, and error cases have not been compared. |
| Data acquisition jobs, progress, failure, cancellation, and reconnect | **Data** workspace starts/reuses and cancels archive jobs; V2 periodically checks backend health | V2: `DataWorkspace.tsx`, `research/client.ts`, `App.tsx`; tests: `DataWorkspace.test.tsx`, `research/client.test.ts`; backend durable archive job tests under `gridlab-studio/tests/test_ticket41_experiments_jobs.py` | **NOT PROVEN.** The V2 client has the calls and UI cases; end-to-end equivalence of job identity, restart/reconnect behavior, and final admitted bytes versus Classic is unverified. |
| Grid Lab / strategy modes, configuration catalogue, guided setup, review, and immutable configuration identity | **Research → Strategy** guided configuration and catalogue review | V2: `src/components/ResearchConfiguration.tsx`, `ResearchWorkspace.tsx`; tests: `ResearchConfiguration.test.tsx`; backend: `tests/test_ticket54_research_configuration.py`, `test_ticket54a_conditional_configuration.py` | **NOT PROVEN.** V2 configuration support is present. No old/new submission and configuration identity comparison is recorded. Any Classic-only mode or control must be enumerated and matched before retirement. |
| Benchmark selection, benchmark execution, result identity, and reuse | **Research → Benchmarks**; benchmark jobs and result navigation | V2: `ResearchBenchmarks.tsx`, `research/client.ts`, `routing.ts`; tests: `ResearchBenchmarks.test.tsx`, `routing.test.ts`; backend: `tests/test_ticket55_benchmark_registry.py`, `test_ticket55a_benchmark_integrity.py` | **NOT PROVEN.** V2 references the backend registry and durable job endpoints; equivalent Classic requests, artifact bytes/identity, and reuse behavior are not demonstrated. |
| Experiments: selected configuration run, parameter search family, bounded inputs, durable progress, cancel/resume/reconnect, failures | **Research → Search / Review / Run**; V2 client polls and reattaches to backend jobs | V2: `ResearchExecution.tsx`, `ResearchWorkspace.tsx`, `research/client.ts`; tests: `ResearchExecution.test.tsx`, `research/client.test.ts`; backend: `tests/test_ticket56_parameter_search.py` and focused durable-job tests | **NOT PROVEN.** The V2 implementation calls the Shared Studio project/search APIs. No side-by-side Classic/V2 request, job identity, trial identity, cancellation, restart, or completed artifact comparison is available. |
| Classic typed Research walk-forward and robustness operations | V2 Search supports selected-run / parameter-family execution; V2 Results exposes backend-produced robustness and walk-forward evidence sections | Classic source: `frontend-typed/src/App.tsx`; V2: `ResearchExecution.tsx`, `ResultsWorkspace.tsx`, `CandidateEvidenceSections.tsx`; Classic UI tests: `frontend-typed/src/App.test.tsx`; V2 tests: `ResearchExecution.test.tsx`, `ResultsWorkspace.test.tsx`, browser specs for Tickets 57–60 | **NOT PROVEN.** Results evidence display is not proof of equivalent execution. Compare the declared old and new requests, identities, artifacts, and intentional differences. Monte Carlo exists as a backend and sealed legacy interface, but was not found as an active Classic typed-frontend action and is not asserted here as a V2 regression. |
| Completed Runs, exact result selection, performance, grid/trade detail, and downloadable evidence where applicable | **Results** catalogue and selected run / benchmark result detail; on-demand result sections include grid and trade evidence | V2: `ResultsWorkspace.tsx`, `GridTradeExplorer.tsx`, `research/client.ts`; tests: `ResultsWorkspace.test.tsx`, `GridTradeExplorer.test.tsx`; browser: `tests/browser/ticket-57-results.spec.ts`, `ticket-58-grid-trades.spec.ts`; backend: `gridlab-studio/tests/test_ticket57_results_workspace.py`, `test_ticket58_grid_trade_evidence.py` | **NOT PROVEN.** V2 owns rendering of typed backend results. The browser specs and seeded workflows are V2 checks, not Classic/V2 artifact equivalence. Classic result download formats and links need an explicit row-by-row disposition. |
| Comparison across completed results and benchmark context | **Results → Compare** section | V2: `ResultsWorkspace.tsx`, `routing.ts`; route tests in `routing.test.ts`; result contract tests: `gridlab-studio/tests/test_ticket57_results_workspace.py` | **NOT PROVEN.** The V2 compare section and route exist; comparison inputs, grouping, exclusions, and outcomes have not been compared against Classic. |
| Candidate selection, eligibility, decision rationale, and handoff | **Candidates** reviews backend-ranked candidates, records a decision, then prepares a handoff manifest | V2: `CandidatesWorkspace.tsx`, `research/client.ts`; tests: `CandidatesWorkspace.test.tsx`; browser: `ticket-59-candidate-evidence.spec.ts`, `ticket-60-candidate-handoff.spec.ts`; backend candidate route/policy tests in `gridlab-studio/tests/test_ticket60_candidate_*.py` | **NOT PROVEN as migration parity.** V2 candidate workflow is implemented against backend policy; this does not prove a Classic equivalent existed or that Classic bookmarks/records resolve to the same candidate identity. Candidate eligibility remains backend-owned. |
| Evidence & audit, provenance, source records, and audit deep links | **Results → Evidence & audit** loads evidence and selected audit record from the backend | V2: `ResultsWorkspace.tsx`, `CandidateEvidenceAudit.tsx`, `routing.ts`; tests: `ResultsWorkspace.test.tsx`, `routing.test.ts`; browser: `ticket-59-candidate-evidence.spec.ts`; backend: `gridlab-studio/tests/test_ticket59_candidate_evidence.py` | **NOT PROVEN.** V2 route parsing preserves V2 result and audit keys. Classic audit URLs and record keys have no verified redirect / context mapping. |
| Durable research job families beyond Search (benchmark, archive, experiment, legacy records) | V2 Research/ Data surfaces bind benchmark, search, and archive jobs to project context; Results catalogue can list backend-owned result types | V2: `research/client.ts`, `ResearchBenchmarks.tsx`, `ResearchExecution.tsx`, `DataWorkspace.tsx`, `ResultsWorkspace.tsx`; backend durable job and result tests cited above | **NOT PROVEN.** A complete family inventory and equivalence matrix is still needed for each Classic job type, including legacy jobs and terminal / interrupted states. No second V2 store is evident: `FastApiResearchProjectClient` says it talks to Shared Studio project endpoints only. That code comment is not an independent store audit. |
| Errors, offline state, stale revision, missing routes, retry, and cancellation | V2 typed client classifies offline/not-found/conflict/stale/outdated errors; views expose retry and job cancellation where supported | V2: `research/client.ts`, `App.tsx`, Data/Research/Results components; tests: `research/client.test.ts`, component tests listed above | **NOT PROVEN.** Unit/component coverage exists in source, but old/new error mapping and end-to-end recoverability have not been compared or verified in this audit. |
| Accessibility, responsive navigation, and production build | V2 has a four-step semantic workflow navigation and responsive styles | V2: `components/WorkflowNav.tsx`, `src/styles.css`; tests: component tests and `tests/browser/research-v2-shell.spec.ts` | **NOT PROVEN.** Source and browser contracts exist; a current production build and complete accessibility / responsive verification are not recorded here. |
| Operations navigation and authority separation | V2 links to Classic Studio Operations and describes control previews in its footer; it does not render a trading activation action | V2: `components/ProductHeader.tsx`, `App.tsx`; shell test: `src/App.test.tsx` | **NOT PROVEN as live Operations behavior.** The V2 browser test and preview surfaces use fixtures/test adapters in parts of their workflow. An Operations preview is not a live venue, command, Paper, Testnet, or qualification integration. Ticket 61 requires Operations unchanged; verify against the deployed Classic route and authority boundary. |

## Deep links, identities, and store boundary

V2 currently parses hashes such as `#/projects/{projectId}/results/...` and has
unit coverage for its own project, job, result, benchmark, section, and audit
keys in `frontend-research-v2/src/routing.test.ts`. V2 is separately mounted at
`/research-v2/`; its router also recognizes copied Classic Experiments job and
Runs job hashes, preserving their IDs. Existing `/studio/` bookmarks continue
to open the Classic compatibility path; a full retirement redirect is not yet
implemented.
Classic uses the typed Studio application and its own route/request contracts.
V2 now has a read-only compatibility view for exact legacy Experiments, Grid
Lab, panel robustness, and adaptive research job identities, backed by the
existing Studio store. A Classic Runs record links to that view for Experiments
jobs, Classic Grid Lab and adaptive history link to their V2 summaries, and
Classic bookmark routes also restore their requested IDs. A legacy candidate
selection artifact was an ephemeral response without a standalone persisted ID;
the compatibility view cannot reconstruct it. These
focused checks do not establish preservation of all
historical job and evidence links. Do not remove Classic routes until every
affected bookmark is redirected or opened in a context-preserving compatibility
view and tested.

The V2 adapter speaks to the Shared Studio backend's project endpoints, and no
V2-only durable job store is apparent in the client. This is not sufficient to
prove that Classic and V2 use the same project records, job namespaces, or
result identities. Confirm the backend persistence boundary and compare exact
identities for identical declared inputs before claiming parity.

## Legacy repository inventory and removal boundary

The Ticket 61 feature worktree does not contain `backtester_old`,
`grid-backtest-core`, or `grid-backtest-saas`. A read-only inventory found them
as ignored nested Git repositories in the sibling checkout
`C:\Users\W4TV5V8\PROJECTS\Codex\backtester`; they are not files tracked by the
canonical parent repository. A later user-directed cleanup removed all three
directories from that checkout on 2026-12-04, including nested histories,
uncommitted source changes, and local data. The sizes and statuses below were
measured before that deletion. The figures exclude nested `.git`, caches, and
`node_modules` from source size; the separate history size is included for
removal-risk visibility.

| Directory | Source files / size | Nested Git tracked paths / history size | Observed state and retained material |
| --- | --- | --- | --- |
| `backtester_old` | 579 / 112.3 MB | 124 / 18.5 MB | Clean nested worktree. Contains historical data (40.4 MB), outputs (42.9 MB), docs, runs, logs, source, and tests. |
| `grid-backtest-core` | 44 / 0.261 MB | 40 / 0.336 MB | 23 dirty status entries in nested Git, including edited source/tests and untracked additions. Preserve or explicitly archive those changes before any removal. |
| `grid-backtest-saas` | 859 / 526.9 MB | 35 / 40.5 MB | 19 dirty status entries. `data/` contains 807 files / 526.4 MB; preserve and identify this data before any removal. |

No import, package/build dependency, or runtime dependency on these directories
was found in `gridlab`, Studio source, `pyproject.toml`, `uv.lock`, or the
canonical frontend package. `tools/check_architecture.py` forbids legacy names
in canonical source, and Ticket 31 tests that boundary. Existing intentional
references include `README.md`, `docs/baseline-report.md`, `AGENTS.md`, the
Ticket 31 issue, old topology diagrams in `docs/*.puml`, the stale legacy
overview `CODE.md`, `TEACH_SKILL_PROMPT.md`, and historical reports/specs under
`analysis/` and `analysis-reports/` that cite concrete source paths and record
migration findings. Preserve historical findings or move them with a stable
archive link; do not make those reports appear to describe current runtime.

Ticket 61 was a frontend parity-gated retirement ticket. Its original non-goals
said not to remove historical artifacts or production archive data. The later
user-directed cleanup removed the three ignored repositories after reviewing
their histories, dirty work, local reports, and data inventory. Historical
source citations in this report remain as evidence of the prior audit; they do
not imply those directories are still available.

## Verification state

This matrix was assembled by inspecting source, existing test names, routes,
backend contracts, and the nested-directory inventory. The bounded dataset
analysis checks are in `frontend-research-v2/tests/ticket61AnalysisParity.test.ts`
and `tests/test_ticket61_research_v2_analysis_parity.py`; each passed once.
Other test references are evidence locations, not claims that those tests passed
in this turn. An isolated browser suite exercises the read-only legacy views and
cross-client project persistence against the real backend and temporary SQLite,
with explicitly synthetic records. Ticket 61 remains incomplete while parity rows, historical access, and
the required full migrated browser and repository verification are unresolved.
