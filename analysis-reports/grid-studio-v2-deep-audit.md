# Grid Studio V2 — Deep Implementation and Readiness Audit

Audit date: 2026-09-14
Repository: `backtester`
Branch: `codex/regime-aware-research-studio-migration`
Audited revision: `a3b8189b12195ad86d640d52d77c585b02f8e7c7`
Scope: the current GridLab Research Studio V2 frontend, its shared Studio backend seams, the V2 ticket map, and proportional verification.

## Executive verdict

Grid Studio V2 is a credible, research-only workflow through project setup, backend-owned data binding, regime-aware configuration, benchmark selection, durable search submission, and immutable Results inspection. The core trust boundary is mostly sound: the browser presents typed backend facts and does not calculate financial metrics, invent dataset readiness, or grant Paper/Testnet/live authority.

It is not complete as a full V2 product and is not ready for candidate qualification, promotion decisions, migration cutover, or any operational trading authority. The next product-critical work remains Tickets 58–61:

| Area | Current judgment | Why |
|---|---|---|
| Project shell and navigation | Working | V2 is independently served at `/research-v2/`, with durable projects, hash deep links, refresh/reopen behavior, optimistic revision handling, and the Classic surface kept separate. |
| Data workspace | Working | Data inventory, analysis versus strict-replay distinction, explicit binding, acquisition lifecycle, and backend-owned readiness are integrated. |
| Strategy configuration | Working | The 60-field regime-aware configuration, Guided/Advanced presentation, conditional disclosure, backend review, immutable save, and project/data identity binding are integrated. |
| Benchmarks | Working with verification debt | Catalogue, project scoping, backend identity sealing, comparison, durable jobs, cancellation, reattachment, and historical-artifact limitations are present. One focused benchmark-reuse test fails because it asserts before the asynchronous worker has run. |
| Search | Working with qualification limits | Selected-configuration and bounded parameter-search flows, planning, domain enforcement, durable lifecycle, progress, cancellation, restart/reattach, compact results, and identity/admissibility seams are present. Capacity is only `PARTIALLY_QUALIFIED`; the full canonical 10,000-trial workload and heartbeat/metadata budgets are not proven. |
| Results catalogue/detail | Working but incomplete | Backend-owned catalogue, exact immutable result loading, provenance, gates, accounting, benchmark differences, deep links, and lazy section retrieval work. The result detail still renders raw partition JSON rather than the intended interactive grid/trade evidence experience. |
| Grid/trade explorer | Not implemented | Ticket 58 is still `ready-for-agent`; there is no real candle/grid-epoch/trade/fill/fee explorer, chart interaction model, or downsampling contract in V2. |
| Comparison/robustness/audit composition | Not implemented in V2 | Ticket 59 is still `ready-for-agent`; robustness is explicitly unavailable and the V2 result page does not compose the required panel/regime/adverse-execution, walk-forward, concentration, stress, and compatibility evidence. |
| Candidate decision/handoff | Not implemented | Ticket 60 is still `ready-for-agent`; V2 has no Candidate port or project-scoped handoff flow. The remaining candidate-selection endpoint is a legacy/development-only route, not the V2 workflow. |
| Migration parity/cutover | Not implemented | Ticket 61 is still `ready-for-agent`; Classic `/studio/` remains the default surface and parity/retirement have not been demonstrated. |
| Operational/live readiness | Not in scope and not granted | The product correctly keeps runtime commands in Classic Operations and the V2 header identifies a read-only research authority. No evidence supports live use or profitability claims. |

Readiness classification: **RESEARCH-ONLY READY WITH CAVEATS** for the implemented Data → Research → Results path; **NOT READY** for a complete Grid Studio V2 release, candidate selection/handoff, migration cutover, or promotion/operational qualification.

## What was inspected

The audit read the repository onboarding contract, context map and relevant domain material, V2 product contract, V2 README, ticket map and tickets 52–61 plus the later research-integrity/capacity tickets, current V2 source, backend route/service seams, unit/browser tests, and the current Git state.

The implementation was assessed against the repository boundary that:

- the backend/domain layer owns calculations, dataset identity/readiness, ranges, replay, jobs, evidence, and gates;
- the browser renders typed backend results and must not recalculate financial metrics or grant authority;
- Data and Experiments are views over one backend-owned archive;
- strict replay requires an identity-bound, continuous, verified range;
- provenance, artifact identity, and candidate gates must fail closed;
- backtests and research are evidence-producing workflows, not proof of profitability or permission to trade.

There is no `docs/adr/` directory in this revision. That is an audit limitation and also a documentation/governance gap: architecture decisions are spread across context documents, tickets, and implementation history rather than being discoverable through the referenced ADR location.

## Implemented workflow, step by step

### 1. Project spine and V2 shell

Tickets 52, 62, and 63 establish the project-scoped shell. The V2 app is a sibling to Classic Studio, mounted at `/research-v2/`, and uses the shared backend and generated OpenAPI TypeScript contracts. The project identity, revision, lifecycle, resume destination, references, and optimistic updates are backend-owned.

The workflow navigation exposes Data, Research, Results, and Candidates. The shell preserves copied hash links and refresh behavior, and the browser suite verifies project creation, navigation, refresh/reopen, stale revision refusal, narrow viewport behavior, and simultaneous availability of V2 and Classic.

The shell is deliberately honest about missing destinations: `DestinationPanel` renders a disabled later-ticket action rather than inventing a dataset, result, gate, metric, or candidate. That is the correct fail-closed behavior for incomplete capability.

### 2. Data selection and research binding

Ticket 53 is implemented. The Data workspace consumes the backend archive inventory and distinguishes analysis from strict replay. A user explicitly chooses a symbol/range and binds the selection to the project. The frontend sends the selection choice; it does not calculate readiness, substitute another symbol, or construct a dataset identity.

The backend protects the project boundary and keeps data-selection changes atomic. The workflow can therefore move from `Dataset bound` to configuration only when the appropriate reference exists. This is one of the strongest parts of the current implementation because it addresses the historical symbol-desynchronization and archive-readiness failure modes.

### 3. Regime-aware strategy configuration

Tickets 54 and 54A are implemented. The backend supplies a 60-field configuration catalogue and activation rules. The V2 UI provides Guided and Advanced modes, field-linked review, conditional controls for range/spacing/sizing policies, validation, and immutable project/data-bound save.

The browser test exercises a real backend data binding, reviews and saves a regime-aware configuration, switches the conditional Range policy, reloads, and verifies the Advanced presentation. The contract is correctly shaped so dormant values are normalized by backend identity rather than accidentally becoming active economic inputs.

### 4. Benchmarks and comparison context

Tickets 55 and 55A are implemented. Benchmark choices are backend-defined and project-scoped. The browser payload contains only the selected kinds and empty parameter objects; the backend resolves data, range, allocation, starting holdings, costs, venue, execution, engine/build, seed, and evaluation identity.

The UI shows benchmark definitions, limitations, sealed artifact identities, provenance, metrics, durable benchmark jobs, cancellation, reattachment, cache hits, comparability, and historical/unverified evidence. A historical artifact is explicitly marked not eligible, which preserves context without confusing it with a regime-aware candidate.

The primary strategy remains separate from benchmark selection. That separation is important: benchmarks are diagnostics and context, not a replacement for the regime-aware configuration.

### 5. Search planning and durable execution

Ticket 56 plus Tickets 64, 66, 68, 71, 72, 75, 76, 78, 80, 81, 84, 85, and 86 establish a substantial backend execution seam. The V2 Research workspace supports selected-configuration and bounded parameter-search modes. The backend owns parameter domains, planning, static infeasibility rejection, data/configuration/benchmark identity, deterministic policies, durable job lifecycle, progress/heartbeat rows, cancellation, restart/reattach, cache reuse, process-parallel execution, compact outcomes, and detailed immutable result artifacts.

The later tickets also reduce the cost of canonical execution and preserve end-to-end phase timings. Tickets 82, 83, 87, and 88 add source/execution identity binding, consistent failure/admissibility behavior, contract-embedded regime evidence, and section-first result artifacts. Ticket 89 is present in the current HEAD and records a large improvement for the small-order compiled execution adapter while preserving parity fingerprints; that is historical ticket evidence, not a fresh performance qualification performed in this audit.

This is a meaningful implementation foundation. It is not equivalent to production capacity certification. Ticket 79 records `PARTIALLY_QUALIFIED`: linear scaling, representative long replay, a 512-trial family, staged compact persistence, cache, retry/restart, and navigation were proven, while heartbeat latency, representative metadata budgets, and the full canonical 10,000-trial workload remain unqualified.

### 6. Results catalogue and immutable detail

Ticket 57 and later result/artifact tickets are implemented. The V2 Results workspace supports:

- backend-owned catalogue filtering and sorting;
- lifecycle/source status and progress display;
- project/job/family/candidate/result identities;
- exact deep-linked search-candidate and benchmark-result loading;
- stale or missing identity errors without replacing the requested result with browser-memory data;
- compact overview metrics and accounting context;
- hard-gate and admissibility posture from the backend;
- provenance, required/unverified sections, schema identity, and limitations;
- benchmark differences only when the backend reports compatibility;
- on-demand loading and caching of integrity-checked result partitions.

The result page has the right trust posture: it labels values as backend evidence and does not recalculate returns, drawdown, fees, holdings, or eligibility. However, the current section UI exposes the loaded partition through a JSON disclosure. That is a valid interim evidence viewer, not the finished operator/researcher experience described by the V2 product contract.

## What is not working or cannot yet be claimed

### P1 — The V2 workflow stops before candidate decision and handoff

Ticket 60 is open. `ResearchProjectPort` has project, Data, configuration, benchmark, search, and Results seams, but no `ResearchCandidatePort`. The Candidates destination falls through to the later-ticket disabled panel. The backend route still visible in the generated schema is `/api/research/candidate-selection`, described as a development-only Ticket 18 artifact; it is not a project-scoped V2 candidate-decision/handoff API.

Impact: a user can produce and inspect research evidence but cannot complete the intended backend-ranked candidate decision, rejected-candidate explanation, immutable handoff manifest, or fail-closed promotion recommendation inside V2. This is the principal functional blocker for calling V2 a complete research product.

Required direction: implement Ticket 60 after the evidence composition work, with backend-only ranking/admissibility, exact project/result/artifact identity, refresh/deep-link persistence, complete-family and hard-gate checks, rejected-candidate reasons, and a content-identified handoff manifest. Do not surface a locally computed eligibility flag as a shortcut.

### P1 — Core result evidence exploration is missing

Ticket 58 is open. In `ResultsWorkspace.tsx`, `grid_and_trades` is routed through a generic lazy section and ultimately renders the backend partition as JSON. There is no chart with result candles, grid plan epochs, paired rung sells, fills, fees, inventory, terminal disposal, zoom/pan, layer toggles, crosshair, linked table selection, or an explicit large-result downsampling contract.

Impact: the user cannot visually verify how the strategy behaved, how grid plan epochs changed, where trades/fills occurred, or how accounting facts relate to price movement. This is especially important for an adaptive/regime-aware system because aggregate headline metrics are insufficient evidence.

Required direction: implement the artifact-backed explorer with a bounded, typed section contract. Preserve exact event/detail access, distinguish missing evidence from computed zero and unavailable evidence, and test materially different execution ledgers/configurations rather than testing only DOM shape.

### P1 — Comparison and robustness evidence composition is missing

Ticket 59 is open. The V2 result page supports a narrow compatible benchmark-difference display, but the `robustness` section is rendered as an availability/reason message and no V2 composition produces the required panel, regime, adverse-execution, walk-forward, concentration, and stress evidence with their gates and provenance.

Impact: benchmark comparison can provide context, but it cannot yet support the broader evidence review needed to distinguish a good-looking single run from a robust candidate. The backend’s fail-closed evidence machinery must not be mistaken for a complete user-facing robustness workflow.

Required direction: implement the backend-owned comparison/robustness artifact family and a durable job path where needed. Render `computed-but-empty`, `incomplete`, `unverified`, and `unavailable` as distinct states. Preserve exact input identities and expose why an item cannot enter candidate ranking.

### P1 — Migration parity and retirement are not proven

Ticket 61 is open. The V2 README explicitly says cutover has not occurred, Classic `/studio/` remains the default, and the footer still says migration has not occurred. No parity matrix demonstrates that every required Classic research workflow has an equivalent V2 path through the same backend seam, and no retirement decision has been earned.

Impact: V2 cannot be described as the replacement Studio. It is an independently built research surface alongside Classic. Removing or deprecating Classic before parity would create a regression in workflow coverage and operator trust.

Required direction: complete Tickets 58–60 first, then perform Ticket 61 with deep-link, refresh, error, accessibility, responsive, identity, and backend-authority parity tests. Retire only paths whose parity rows are genuinely proven; keep compatibility wrappers where the contract requires them.

### P2 — Global durable-job status is still a static placeholder

`ProductHeader.tsx` displays `No active jobs` unconditionally and its own comment says the durable-job contract is deferred to a later ticket. This was honest when the shell had no durable V2 job contract. The current V2 now starts benchmark/search jobs and presents per-workspace job cards, so the persistent header state is no longer a faithful summary of the system.

Impact: a user can start durable work, navigate away, and see a header that says there are no active jobs. The per-workspace cards still provide reattachment, so this is not a loss of the underlying job, but it weakens cross-navigation discoverability and can mislead users about active work.

Required direction: add a read-only, project-scoped durable-job summary port or shared backend endpoint. Show queued/running/resumable/cancelling/failed/completed states with links back to the owning project and preserve the “no second job store” rule.

### P2 — Results port feature detection is incomplete

`isResearchResultsPort` checks `loadResultsCatalogue`, `getSelectedSearchResult`, and `getBenchmarkResult`, but not `getSearchResultSection`, even though `ResultsWorkspace` calls the latter for non-overview search-result sections. A partial adapter can therefore pass the guard and then fail with `undefined is not a function` when a lazy section is opened.

Impact: this is a narrow adapter/contract robustness defect. The concrete production client implements the method, and the current full V2 unit suite uses a complete mock, so it is not evidence of a current default-client failure. It does make partial ports and future migration seams unsafe.

Required direction: include every required method in the guard and add a negative contract test proving a partial Results port is rejected before rendering.

### P2 — Benchmark-reuse verification is timing-sensitive and currently fails

The isolated test `test_ticket65_benchmark_comparability.py::test_completed_artifact_reuse_is_project_bound_and_job_access_is_scoped` failed during this audit. It expected the monkeypatched execution list to contain the first job immediately, but the observed list was empty in isolation; in a combined run the same assertion observed two IDs. The implementation dispatches the heavy job through a daemon thread, while the test asserts without waiting for the durable terminal state.

Impact: the test is nondeterministic/incorrectly synchronized and cannot certify the intended “completed artifact reuse queues no duplicate execution” behavior. The audit did not establish a production duplicate execution; it established that the verification seam is unreliable.

Required direction: wait on the durable job state with a bounded polling helper, then assert execution count, cache identity, project isolation, and job access scope. Keep the test deterministic and retain a separate concurrency regression for two simultaneous bind attempts.

### P2 — The committed browser suite has one failure

The V2 Playwright run executed 10 tests: 9 passed and 1 failed. The failing test is `research-v2-shell.spec.ts` — “selects backend benchmark choices without changing the primary strategy”. Its mock project is intentionally not persisted in the backend, but the test mocks the project-scoped benchmark job route as `**/api/studio/research/benchmarks/jobs` while the client requests `?project_id=project-ticket55-browser`. The request misses the mock and reaches the real backend, which correctly returns `Research project not found`.

Impact: the product client’s project-scoped query behavior is correct, but the committed browser gate is red and the test does not exercise the intended benchmark interaction. A red browser gate should block release claims until repaired.

Required direction: match the query-bearing URL in the test (or use a URL predicate), assert that all expected requests were intercepted, and rerun the single test plus the browser suite. Keep the real-backend tests separate from mocked-contract tests so a missing fixture cannot be mistaken for a production regression.

### P2/P3 — Documentation and ticket map drift

The V2 README still describes Data, configuration, search, Results, evidence, and candidate work as placeholders, even though substantial portions of Data through Results are now implemented. The ticket files mark Tickets 82–89 resolved, while sections of the map still describe older frontiers or stale “next ticket” language. Ticket 89 is in the current HEAD, but stale map text can cause the next agent to repeat completed work or miss the actual frontier at Tickets 58–61.

Required direction: update the V2 README to state the implemented slices and known limitations, refresh the map after each integration branch, and add a one-page readiness matrix linking product capability → backend route → UI path → focused test → open ticket.

### P3 — Technical warning/deprecation debt

The focused backend suite passes but reports:

- Pydantic warnings because `schema` shadows a parent attribute in `ResearchJobIdentity` and `CandidateSelectionArtifact`;
- Starlette/httpx deprecation around the current TestClient combination;
- FastAPI `on_event` deprecation in `app.py`.

These do not currently block the implemented workflow, but they make future framework upgrades noisier and can conceal real regressions. Resolve them in a maintenance ticket without changing the domain vocabulary or generated contract accidentally.

### P3 — Historical benchmark label is hard-coded

`HistoricalArtifactCard` labels the record `Audited XRPEUR legacy price-drift result`. If the backend ever returns a different historical artifact, the identity display and heading can disagree. The existing catalogue may intentionally contain that one audited artifact, so this is a resilience issue rather than a confirmed current-data defect.

Required direction: render the backend-provided symbol/artifact label and keep the historical/not-eligible qualification explicit.

## Backend and domain integrity assessment

### Strong points

- Project, data selection, configuration, benchmark selection, search, result, and artifact identities are backend-bound and project-scoped.
- The browser sends choices and displays typed facts; it does not calculate financial values or infer readiness.
- Strict replay prerequisites are checked in the backend before execution.
- Durable work has explicit lifecycle, cancellation, restart/reattach, progress, cache, and identity seams.
- Result provenance distinguishes computed evidence from unverified sections; an empty regime cell is not automatically treated as an implementation failure.
- Artifact and admissibility logic is fail-closed for failed/non-executed trials, stale/corrupt/unreachable artifacts, mismatched identities, malformed gates, and contradictory persisted eligibility.
- Section-first artifacts are the correct scalability direction: compact overview metadata is separate from heavy grid/trade/performance/regime partitions.
- The system continues to separate base asset, quote asset, base holdings, grid inventory, grid allocation, grid plan epoch, paired rung sell, and terminal disposal in the domain-facing result model rather than reducing everything to ambiguous “position” or “cash” language.

### Risks that remain

- Backend integrity capabilities are ahead of the V2 presentation. A durable artifact existing in the backend does not mean the corresponding V2 evidence review is complete.
- Ticket 17/panel evidence remains a research-integrity frontier in the historical project narrative. Ticket 46 plumbing is recorded as resolved, but production-scale full-panel execution/gate outcomes are not equivalent to plumbing completion. Candidate decisions must continue to fail closed until actual evidence satisfies the declared gates.
- Capacity evidence is representative and partial. Do not use the Ticket 79 qualification as a blanket guarantee for the full staged workload or arbitrary user search domains.
- The V2 header and workflow state model do not yet provide one cross-navigation job surface.
- The result section contract is typed, but the UI’s generic JSON display makes it harder for researchers to spot economic/accounting anomalies than a domain-specific explorer would.

## Test and verification evidence

Commands used the repository-pinned Node/pnpm toolchain where applicable. The first attempt with the system pnpm was rejected by the repository’s engine requirement; the pinned toolchain then passed typecheck/build/unit checks.

| Verification | Result | Interpretation |
|---|---|---|
| `frontend-research-v2` typecheck | PASS | `tsc -b --pretty false` completed successfully. |
| `frontend-research-v2` Vitest | PASS | 11 test files, 74 tests passed. |
| `frontend-research-v2` build | PASS | Vite build completed successfully; generated output was restored after the audit. |
| `frontend-research-v2` Playwright | 9/10 PASS | One benchmark mock/URL interception failure; see P2 finding above. |
| Backend Tickets 52–57 focused suite | PASS | The corrected focused set completed at 100% with no assertion failures. Warnings remain as listed above. |
| Ticket 65 benchmark-reuse test, isolated | FAIL | Immediate assertion races the daemon worker; this is a verification defect until synchronized. |
| Combined broad backend experiments | Not used as a release gate | The broad run was interrupted after failures/slow work; it was too wide for a focused V2 audit and does not replace a clean complete gate. |
| Ticket 76 process-parallel suite | Interrupted | The process-parallel workload was too slow for the proportional audit window; historical ticket evidence was retained but not relabeled as fresh verification. |
| Full `verify_baseline.py` | Not run | The user asked for an audit, not a complete merge/release gate; repository instructions explicitly prohibit speculative expensive baseline runs. |

The generated browser failure artifacts are useful for diagnosis. The key trace is under `gridlab-studio/frontend-research-v2/test-results/` for the failed benchmark test; the error context identifies the request-mocking mismatch.

## Recommended improvement sequence

### Now: restore a green and trustworthy verification baseline

1. Repair the benchmark browser mock to match the query-bearing project-scoped jobs URL; run that test and then the V2 browser suite.
2. Synchronize Ticket 65 around durable terminal state and add an explicit simultaneous-bind/no-duplicate-execution regression.
3. Add the missing `getSearchResultSection` feature-detection check and a partial-port negative test.
4. Resolve or track the Pydantic, Starlette/httpx, and FastAPI lifecycle warnings.
5. Refresh the V2 README and map so current capability and open frontier are unambiguous.

### Next: Ticket 58 — make Results explainable

Build a domain-specific, section-first grid/trade explorer. The backend should expose an immutable, identity-bound explorer contract with bounded ranges and exact detail links. The UI should provide a readable chart, grid plan epoch layers, trades/fills/fees, inventory/accounting context, a linked table, and honest missing/empty/unavailable states. Add behavior tests with materially different configurations and ledgers, not only snapshot/shape tests.

### Then: Ticket 59 — compose robustness evidence

Define the exact comparison dimensions and evidence identities. Implement panel/regime/adverse execution, walk-forward, concentration, and stress composition with durable jobs where needed. Display compatibility failures, incomplete evidence, computed-but-empty sections, and unverified sections distinctly. Keep all ranking and gate outcomes backend-owned.

### Then: Ticket 60 — add candidate decision and handoff

Expose only backend-ranked, admissible candidates from complete evidence families. Persist rejected candidates and reasons, bind every decision to project/configuration/data/range/benchmark/engine/build/artifact identities, and create a content-identified handoff manifest. Refresh and deep-link tests must prove that browser memory cannot replace immutable backend records.

### Finally: Ticket 61 — prove parity and cut over deliberately

Create a parity matrix for every required workflow, including errors, cancellation, refresh, deep links, responsive layout, keyboard/accessibility behavior, and backend-authority claims. Retire or redirect Classic paths only after all relevant rows pass. Preserve operational/runtime boundaries and compatibility wrappers where they remain part of the contract.

### Parallel engineering hygiene

- Add a single, read-only durable-job summary seam for the V2 header.
- Keep expensive capacity qualification separate from ordinary UI verification and record machine/resource conditions with every performance claim.
- Add route-level tests that prove actual backend execution and artifact identity, not just generated schema shape.
- Keep the research-only boundary visible in every result/candidate state; never turn an evidence screen into Paper/Testnet/live authorization by implication.

## Final status summary

What works: the current V2 can create and reopen projects, explicitly bind backend-admitted data, configure a real regime-aware strategy, select and compare backend-owned benchmarks, plan/submit durable research, monitor/cancel/reattach work in the relevant workspace, and inspect immutable backend Results with provenance, accounting, gates, and limitations.

What does not work cleanly: the committed browser gate is red, the benchmark-reuse test is not synchronized, the global job indicator is static, the Results adapter guard is incomplete, and warning/documentation debt reduces confidence.

What is not yet implemented: interactive grid/trade evidence, full comparison/robustness/audit composition, candidate ranking/decision/handoff, and migration parity/retirement.

The next safe implementation frontier is **Ticket 58**, after repairing the verification defects above. The next claim that must remain blocked is **candidate/promotion readiness** until Tickets 58–60 produce and validate the complete backend evidence chain. The product should continue to be presented as a research/evidence workspace, not as proof of profitability and not as permission to trade real funds.
