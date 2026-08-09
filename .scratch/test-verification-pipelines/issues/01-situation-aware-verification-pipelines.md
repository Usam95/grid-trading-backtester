# TESTPIPE-01 — Situation-aware verification pipelines

Type: implementation
Status: resolved
Labels: ready-for-agent
Blocked by: none

## What to build

Implement the accepted specification in `../spec.md`: a fast per-change verification loop, a complete merge gate, a research-integrity lane for expensive genuine execution, and deterministic automatic routing based on changed paths.

## Acceptance criteria

- [x] A documented `fast` pipeline omits repository-wide coverage, Playwright, and tests marked `research_integrity` while retaining static architecture/quality checks and bounded behavior tests.
- [x] The historical baseline command remains a complete merge gate and does not silently lose research-integrity or browser coverage.
- [x] A `research-integrity` pipeline runs the production-loader, resampling, panel, walk-forward, and adverse-execution evidence tests explicitly.
- [x] An `auto` command selects `docs`, `frontend`, `fast`, or `research-integrity` from changed paths and prints its decision.
- [x] Python parallelism is bounded and file-oriented; tests that depend on module-scoped fixtures or global app state remain deterministic.
- [x] Frontend fast verification keeps OpenAPI/generated-contract validation, typechecking, unit tests, and build while full verification also runs Playwright.
- [x] Expensive tests are marked without weakening their assertions or replacing real execution with shape-only mocks.
- [x] Profile-selection and command-composition tests failed before implementation and pass afterward.
- [x] The verification strategy documents routing, commands, evidence meaning, advisory timing budgets, and the rule that a fast pass is not a full/research-integrity pass.
- [x] Focused profile tests, representative pipeline runs, and final code review are recorded below.

## Test strategy

1. Public profile-selection tests cover explicit and auto routing from representative path sets.
2. Public command-composition tests prove each profile includes and excludes the correct stages.
3. Frontend verifier tests prove fast/full script selection.
4. Marker collection tests prove the expensive Ticket 17/46 scenarios are absent from fast selection and present in research-integrity selection.
5. Run the fast profile and record elapsed time.
6. Run the research-integrity profile or its bounded representative subset and record elapsed time.
7. Run the complete gate once at the end with an explicit upper execution window; if infrastructure prevents completion, report that honestly.

## Out of scope

- Strategy or research-evidence semantic changes.
- Removing expensive tests.
- Claiming timing guarantees independent of machine resources.

## Answer

Implemented situation-aware verification through `tools/verify.py`, with deterministic `auto`, `docs`, `frontend`, `fast`, `research-integrity`, and `full` profiles. The historical `python tools/verify_baseline.py` entry point now composes the same complete full gate. Frontend fast/full script selection is explicit, Python parallelism is capped at 1–8 workers using `--dist loadfile`, every command reports exit status and elapsed time, and advisory profile budgets warn without creating machine-dependent failures.

Research classification is module-complete for Ticket 16 walk-forward (4 tests), Ticket 17 panel/regime/adverse evidence (34 tests), and Ticket 46 production panel/resampling/jobs (9 tests): 47 tests total. Assertions and real execution inputs were not weakened.

Verification evidence:

- Profile/command and frontend-selection tests: 16 passed; an additional baseline-entry-point regression test was added after the complete gate exposed an import failure.
- Final fast profile: 122 passed; pytest 13.98 s; complete profile elapsed 41.0 s against a 90 s advisory budget.
- Frontend fast profile: 57 Vitest tests passed plus generated-contract validation, typecheck, and production build; 73.8 s.
- Research-integrity evidence: the original 34 expensive tests passed in 370.49 s (399.6 s complete profile); the 13 newly classified walk-forward/resampling/identity/fail-closed tests passed separately in 20.8 s. Together every one of the 47 classified tests was executed.
- Two-axis low-cost-agent review: Standards found one duplicated documentation predicate; Spec found missing walk-forward/resampling classification, advisory budgets, tracker evidence, and formatting noise. All findings were addressed.
- Historical complete gate: startup/import and static-quality defects discovered by the first two attempts were fixed with regression coverage. The corrected attempt reached the parallel coverage suite but exceeded the explicit 20-minute upper window and was terminated; leftover pytest/uv child processes were identified by exact command line and stopped. This is recorded honestly as incomplete, not a full pass.

Known warnings are pre-existing FastAPI deprecations, Pydantic `schema` shadowing, NumPy timezone conversion warnings, jsdom `scrollTo` notices, and a broken user PowerShell profile reference to Anaconda. None changed verification outcomes.
