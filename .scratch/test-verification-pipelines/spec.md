# Situation-aware verification pipelines

## Problem Statement

The repository's single canonical verification command treats every change as if it were a release-critical research-integrity change. It installs and verifies the complete typed Studio, runs browser tests, executes 624 Python tests serially, computes branch coverage over both workspaces, and includes multi-million-row production-archive integration fixtures. A representative Ticket 46 test creates about 3.1 million minute rows and takes 218 seconds without coverage; the nine-test file takes 369 seconds. Coverage adds about 1.8x overhead on a representative research test. Consequently, ordinary change feedback takes tens of minutes and can exceed one hour, which discourages frequent verification without providing proportionate information for every change.

## Solution

Provide explicit, situation-aware verification profiles that preserve the complete research-integrity evidence while making the default edit-feedback loop fast:

- `fast`: bounded tests and static checks suitable after each implementation slice.
- `full`: the complete merge gate with branch coverage and browser verification.
- `research-integrity`: expensive real execution, production-loader, resampling, panel, and adverse-execution checks used when research/data semantics change and in scheduled verification.
- `auto`: route a working-tree change to the narrowest safe profile and print the selected profile and reasons.

Expensive tests remain executable and mandatory in the appropriate profile. No test may be weakened into a shape-only assertion merely to reduce runtime.

## User Stories

1. As a developer, I want a fast verification command after each small change, so that I can discover regressions while the change is still fresh.
2. As a developer, I want the selected pipeline and routing reasons printed, so that I understand what was and was not verified.
3. As a reviewer, I want a complete merge gate, so that fast feedback is not confused with release readiness.
4. As a research engineer, I want expensive real execution tests preserved, so that performance work does not weaken evidence integrity.
5. As a research engineer, I want a dedicated research-integrity profile, so that changes to data identity, resampling, panel evidence, walk-forward evidence, or adverse execution receive the correct checks.
6. As a frontend engineer, I want frontend-only changes to avoid unrelated Python research execution, so that UI feedback remains quick.
7. As a documentation author, I want documentation-only changes to avoid engine and browser suites, so that prose changes receive proportionate verification.
8. As a CI operator, I want deterministic profile commands with stable exit codes, so that each profile can become an independent pipeline.
9. As a maintainer, I want tests classified by behavioral cost and evidence role, so that expensive coverage is intentional rather than accidental.
10. As a maintainer, I want safe file-level Python parallelism, so that independent test modules use available CPU without duplicating module-scoped fixtures across workers.
11. As an operator, I want time budgets and slowest-test reporting, so that a new performance regression is visible immediately.
12. As an agent, I want one documented routing table, so that I can choose the correct verification profile without guessing.
13. As a reviewer, I want reports to state the profile actually run, so that a fast pass is never presented as a full or research-integrity pass.
14. As a developer, I want the historical `python tools/verify_baseline.py` command to remain a complete gate, so that existing automation is not silently weakened.

## Implementation Decisions

- Keep the existing baseline entry point backward compatible as the complete merge gate.
- Add a profile-oriented verification entry point with explicit `auto`, `docs`, `frontend`, `fast`, `full`, and `research-integrity` selections.
- Auto-routing is advisory but deterministic: documentation-only changes choose `docs`; typed Studio-only changes choose `frontend`; research/data/evidence changes choose `research-integrity`; other Python/product changes choose `fast`; mixed or verification-infrastructure changes fail upward to the stricter applicable profile.
- Python tests use named pytest markers for expensive research-integrity behavior. Marker selection changes scheduling, not assertions.
- Add `pytest-xdist` and use bounded file-level distribution. File-level distribution preserves module-scoped fixtures and isolates global FastAPI/SQLite state by worker process.
- The full profile retains branch coverage. The fast profile does not collect repository-wide coverage.
- The frontend verifier accepts a bounded profile: fast frontend verification omits browser tests but keeps contract generation, typechecking, unit tests, and production build; complete verification retains Playwright.
- Verification reports record profile, commands, exit codes, elapsed time, and selected routing reasons.
- Performance budgets initially warn with actionable slow-test output rather than making timing-dependent pass/fail assertions on heterogeneous machines.
- The `fast` Python selection is an intentionally bounded smoke contract: verification-profile tests plus canonical adaptive-grid and epoch-transition tests. Broader component tests are run explicitly while editing; `full` remains the complete gate.
- Complete Ticket 16, Ticket 17, and Ticket 46 modules are classified as `research-integrity`, keeping walk-forward, data identity, resampling, panel evidence, durable jobs, and adverse execution in one explicit lane.

## Testing Decisions

- Test the command-selection seam: given a declared profile or representative changed paths, assert the exact verification stages selected.
- Test the CLI seam: each profile has deterministic help, validation, routing output, and exit propagation.
- Test the frontend-verifier seam: fast excludes Playwright; full includes it; both retain typed contract checks.
- Test pytest classification through collection/marker assertions rather than mocking research internals.
- Keep at least one genuine production-loader-to-panel-evidence test in the research-integrity profile.
- Preserve route-level tests for durable job lifecycle and evidence sensitivity.
- Do not assert absolute wall-clock deadlines in ordinary tests. Record timings and enforce structural cost controls: marker placement, bounded fixtures in fast tests, and no research-integrity selection in the fast profile.
- Reuse existing baseline contract tests and frontend verifier scripts as the highest public seams.

## Out of Scope

- Weakening Ticket 17 or Ticket 46 evidence requirements.
- Replacing genuine execution tests with shape-only mocks.
- Changing strategy, accounting, dataset identity, or promotion semantics.
- Introducing distributed CI infrastructure or a hosted scheduler.
- Guaranteeing identical wall-clock times on all machines.

## Further Notes

Measured on 2026-08-09: 624 Python tests were collected; Ticket 17 took 81 seconds for 34 tests; canonical adaptive plus epoch-transition tests took 16 seconds for 97 tests; Ticket 46 took 369 seconds for nine tests, with one real production-loader test taking 218 seconds. A representative research test increased from 12.4 seconds to 22.1 seconds with branch coverage.
