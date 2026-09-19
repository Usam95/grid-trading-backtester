# 90 — Restore deterministic V2 verification gates

**Type:** implementation / testing / research-studio

**What to build:** Make the Research Studio V2 verification baseline deterministic and release-trustworthy. A passing result must prove the intended project-scoped browser workflow and durable benchmark reuse behavior rather than depending on timing or accidentally reaching an unrelated backend fixture.

**Blocked by:** None — can start immediately.

**Status:** resolved

## Why this ticket exists

The V2 browser suite currently has one failed test because a project-scoped benchmark-jobs request includes a query parameter that the mock route does not match. The backend is correctly returning `Research project not found` for the unpersisted mock project, but the test is not exercising the intended benchmark workflow.

The benchmark-reuse regression is also not synchronized with the durable worker lifecycle. Its assertion can observe no execution when the worker has not started yet, or more than one execution when asynchronous work from a combined run is still settling. The test therefore cannot certify the cache/reuse contract even though the underlying production path is project-scoped and identity-bound.

This ticket is verification hardening. It must not duplicate Ticket 58's selected-result cache-scope or Results-port capability work; Ticket 58 remains the owner of those product-contract changes.

## Required behaviour

- The benchmark browser fixture intercepts the exact project-scoped request shape, including query parameters, and proves that all expected requests were handled by the fixture.
- Benchmark reuse tests wait on the durable job lifecycle with bounded polling rather than relying on daemon-thread scheduling.
- A completed compatible artifact is reused without starting a duplicate heavy execution; an identity change queues new work; a different project cannot read or reuse the first project's job or artifact.
- Test cleanup leaves no running worker or durable job that can contaminate a later test.
- The affected V2 verification commands pass with no known assertion failures. Existing framework warnings may remain only when recorded as explicit follow-up debt.

## Acceptance criteria

- [x] The V2 benchmark browser test passes against the real backend harness and verifies benchmark selection, save response, project revision, and Search-stage readiness.
- [x] The browser fixture uses a URL-aware project-scoped matcher and fails with a diagnostic if an expected request reaches the real backend unexpectedly.
- [x] The benchmark-reuse regression waits for the first durable job to reach the required terminal state before asserting execution count.
- [x] The reuse regression proves exactly one execution for a compatible completed artifact, a new execution for an economic/engine identity mismatch, and refusal across project boundaries.
- [x] A concurrent-bind or equivalent race test proves that two equivalent submissions cannot create duplicate heavy work.
- [x] The focused V2 frontend typecheck, unit suite, browser test, and focused benchmark backend suite pass from a clean test state.
- [x] The ticket Answer records the exact commands, pass/fail counts, warnings, and any remaining test-environment limitations.

## Non-goals

- Do not implement the interactive grid/trade explorer; that remains Ticket 58.
- Do not add a second job store or replace the existing durable lifecycle.
- Do not weaken identity, project isolation, artifact integrity, or fail-closed admissibility rules to make tests pass.
- Do not run the complete historical baseline gate unless a release decision separately requires it.

## Verification and handoff

Use one focused red/green loop for the browser fixture and one isolated red/green loop for benchmark reuse. Then run the affected V2 frontend checks and focused backend regression once. Report whether any result is fixture-backed, canonical-engine-backed, or only a contract/adapter test.

## Answer

Implemented deterministic Ticket 90 verification gates.

- The V2 benchmark fixture now matches the exact `GET /api/studio/research/benchmarks/jobs?project_id=...` request, mocks the Search jobs request required after navigation, and fails immediately with a diagnostic for any unexpected `/api/**` request. The browser assertion verifies the save body, returned revision `5`, and the mounted Search stage.
- Benchmark lifecycle tests use bounded polling of durable job status and heavy-job capacity, with explicit cleanup assertions that no benchmark job remains active and no admission remains held.
- Compatible completed evidence is reused within its owning project with exactly one heavy execution. Economic, engine, build, dataset, and range identity changes each create new heavy work. Concurrent equivalent submissions produce one durable job and one heavy execution; the competing submission is rejected with `409`.
- Benchmark artifacts are stored with project-bound artifact ids and all catalogue/admission/comparison lookups enforce the artifact request's project owner. A different project cannot read or reuse the first project's job or artifact and must execute its own work. Ticket 58's selected-result cache scope and Results-port capability work were not duplicated.

Verification evidence:

| Command | Result | Evidence class |
| --- | --- | --- |
| `.\.venv\Scripts\python.exe -m pytest gridlab-studio/tests/test_ticket65_benchmark_comparability.py -q` | 37 passed | Durable SQLite lifecycle, identity, isolation, and concurrency regression; deterministic canonical benchmark helper used for sealed test artifacts |
| `.\.venv\Scripts\python.exe -m pytest gridlab-studio/tests/test_ticket65_benchmark_comparability.py::test_completed_artifact_reuse_is_project_bound_and_job_access_is_scoped -q` | 1 passed | Isolated durable reuse/isolation regression |
| `.\.venv\Scripts\python.exe -m pytest gridlab-studio/tests/test_ticket55_benchmark_registry.py gridlab-studio/tests/test_ticket57_results_workspace.py gridlab-studio/tests/test_ticket64_research_job_lifecycle.py -q` | 33 passed | Affected backend contract and result/lifecycle regression suites |
| `.\.venv\Scripts\python.exe -m ruff check gridlab-studio/backend/app.py gridlab-studio/backend/benchmark_registry.py gridlab-studio/backend/research_results.py gridlab-studio/backend/studio_runs.py gridlab-studio/tests/test_ticket65_benchmark_comparability.py` | passed | Static quality check |
| `$env:Path='C:\Users\W4TV5V8\PROJECTS\Codex\backtester\.tools\node-v24.14.0-win-x64;'+$env:Path; & '..\..\.tools\pnpm-portable.cmd' run typecheck` from `gridlab-studio/frontend-research-v2` | passed | V2 type/contract evidence |
| `$env:Path='C:\Users\W4TV5V8\PROJECTS\Codex\backtester\.tools\node-v24.14.0-win-x64;'+$env:Path; & '..\..\.tools\pnpm-portable.cmd' run test` from `gridlab-studio/frontend-research-v2` | 11 files, 74 tests passed | V2 unit/adapter evidence |
| `$env:Path='C:\Users\W4TV5V8\PROJECTS\Codex\backtester\.tools\node-v24.14.0-win-x64;'+$env:Path; & '..\..\.tools\node-v24.14.0-win-x64\node.exe' 'node_modules\@playwright\test\cli.js' test tests/browser/research-v2-shell.spec.ts -g 'selects backend benchmark choices without changing the primary strategy'` | 1 passed | Fixture-backed browser workflow against the real backend harness |
| `$env:Path='C:\Users\W4TV5V8\PROJECTS\Codex\backtester\.tools\node-v24.14.0-win-x64;'+$env:Path; & '..\..\.tools\node-v24.14.0-win-x64\node.exe' 'node_modules\@playwright\test\cli.js' test` | 10 passed | Browser workflow and regression evidence |

Warnings and environment limitations:

- Backend runs retain existing warnings: Starlette/httpx TestClient deprecation, FastAPI `on_event` deprecation, and Pydantic `schema` field-shadow warnings at `backend/schemas.py:482` and `:3937`.
- Browser runs retain the same Pydantic warnings and Node's `NO_COLOR`/`FORCE_COLOR` warning.
- Windows sandboxed Vite/Vitest/Playwright process spawning returned `EPERM`; the required frontend unit/browser commands were rerun successfully with the repository's vendored Node/pnpm toolchain under the approved escalated execution. No historical complete baseline gate was run, per ticket scope.
- Existing unrelated generated-dist changes remain uncommitted and were not included in the Ticket 90 commit.
