# 56 — Configure and execute durable parameter search

**What to build:** Allow the operator to execute the selected regime-aware
configuration directly or declare which parameters are searched, review the
complete immutable execution plan, then start one reproducible durable research
job whose evidence is preserved for later analysis and candidate selection.

**Blocked by:** 55 — Store and reuse identified benchmark results; 55A — Harden
benchmark project isolation and identity semantics.

**Status:** resolved (2026-08-30) — closure consistency cleanup complete.

## Frontend target (Research Studio V2)

Implement Execution mode, Search, and Review/Run as the remaining guided stages
inside the Research destination in `frontend-research-v2`. Follow
`research-studio-v2-ui-contract.md`; preserve the shared shell, project context,
and persistent jobs affordance. The browser submits typed domains and renders
backend preview/execution facts; it does not implement a second optimizer,
budget policy, job store, or ranking engine.

## Current problem

A few example search dimensions exist, but the desired workflow needs a complete
backend-supported parameter catalogue, practical range guidance, fixed safety and
accounting assumptions, bounded execution, and protection against selecting one
isolated lucky result. The workflow also needs a direct path for executing the
already selected configuration without forcing the operator to invent a
parameter search.

## Required behaviour

- Present two explicit execution modes after a valid immutable configuration is
  bound to the project:
  - **Run selected configuration** executes exactly that saved effective
    configuration as one reproducible trial.
  - **Run parameter search** evaluates a backend-normalized family derived from
    the saved configuration and the declared search domains.
- Both modes use the same backend-owned preview, immutable execution identity,
  durable job/store boundary, progress, cancellation, restart/resume,
  reattachment, and evidence contracts. Do not create a separate synchronous
  or browser-owned path for the single-configuration mode.
- The final review identifies the execution mode and shows the dataset/range,
  saved configuration, benchmarks, fixed and searched parameters, trial count,
  allocation/accounting, costs, execution assumptions, venue rules,
  validation/fold design, seed where relevant, estimated work/runtime, and
  storage estimate before **Start research run** is enabled.
- The selected-configuration mode submits no search domains, produces exactly
  one attempted trial, and proves that the executed effective configuration
  identity matches the project-bound configuration identity. It must not
  silently apply optimizer defaults or mutate the saved configuration.
- Derive searchable parameters from the canonical regime-aware catalogue. Each
  parameter can be fixed or assigned a legal discrete/range/domain definition
  with unit, scale, resolution, and mapping.
- Keep data, allocation/accounting, costs, execution assumptions, venue rules,
  risk limits, safety gates, evaluation design, and benchmark identities fixed
  unless the backend explicitly declares a dimension search-eligible.
- Backend preview returns normalized domains, raw combination count where
  meaningful, bounded evaluated-trial budget, validation/fold plan, seed,
  estimated work/runtime classification, storage estimate, and warnings before
  submission.
- Use the canonical deterministic search procedure already accepted by the
  domain: bounded enumeration where appropriate and staged seeded exploration
  only where implemented and justified. Do not silently substitute random search.
- Persist the complete strategy search family identity, generated/evaluated
  points, failures, early rejections, checkpoints, benchmark references, and
  evaluation evidence. Trials hidden by UI filtering remain part of the family.
- Execute through the existing durable research-job boundary with bounded
  concurrency, progress phases, cooperative cancellation, restart/resume rules,
  and reattachment after browser closure.
- A cancelled, interrupted, partially evaluated, or identity-incompatible search
  cannot present a selected winner as complete.

## Acceptance criteria

- [x] The operator can choose **Run selected configuration** or **Run parameter
  search** after saving and binding a valid configuration.
- [x] Selected-configuration mode runs exactly one trial using the bound
  effective configuration identity and the same durable lifecycle and evidence
  path as search.
- [x] The immutable review clearly identifies the execution mode and all data,
  configuration, benchmark, accounting, cost, execution, venue, evaluation,
  budget, and identity inputs before **Start research run** is enabled.
- [x] Every backend-declared search-eligible parameter can be configured; fixed
  and prohibited dimensions are visibly distinguished.
- [x] Invalid domains, excessive budgets, inadequate data/warm-up, and unsafe
  combinations fail before expensive execution with exact backend reasons.
- [x] Review exposes the immutable search-family identity and all fixed
  assumptions before start.
- [x] Refresh or browser closure reconnects to the same job without duplicate
  execution.
- [x] Same identities and seed reproduce the same generated trial family; changed
  domains, fixed assumptions, data, or engine produce a different identity.
- [x] Results retain every attempted trial and failure needed for
  multiple-testing treatment; the browser cannot delete losing trials.
- [x] Tests prove domain normalization, budget bounding, determinism, materially
  different configuration evidence, cancellation, restart/reattach, and
  fail-closed partial completion.

## Non-goals

- Do not implement unbounded Bayesian optimization or manual winner cherry-picking.
- Do not make a separate ad-hoc backtest button that bypasses project identity,
  benchmark comparability, durable execution, or preserved evidence.
- Do not open or consume the locked promotion holdout.
- Do not rank or hand off the final candidate in this ticket.

## Verification and handoff

Run focused single-configuration and domain/search-producer tests, durable job
lifecycle tests, API contracts, affected frontend tests, and real backend browser
submissions for both execution modes using a bounded development dataset. Prove
the selected-configuration submission executes one identity-matching trial and
the search submission executes its reviewed bounded family. Report trial count,
execution type, elapsed time, and whether evidence was fixture, reduced-scale,
or full-scale.

The primary agent owns search-family semantics, deterministic generation,
budgets, durable lifecycle, integration, review, and final acceptance. It may use
GPT-5.4 mini or another cheaper capable worker for bounded form rendering or
focused tests, but must review the complete diff and personally verify every
acceptance criterion.

## Required branch, commit, merge, and next ticket

- Integration base: `codex/regime-aware-research-studio-migration`, with Tickets
  55 and 55A merged
- Feature branch: `codex/ticket-56-parameter-search`
- Required commit message: `feat(research): execute durable parameter search`

```powershell
git switch codex/regime-aware-research-studio-migration
git status --short
git switch -c codex/ticket-56-parameter-search
```

After implementation and focused verification, resolve this ticket with its
evidence-backed `Answer`, stage only ticket-owned files, create the required
commit, and confirm a clean feature branch. The integrator then runs:

```powershell
git switch codex/regime-aware-research-studio-migration
git merge --no-ff codex/ticket-56-parameter-search
git status --short
```

Report `COMPLETE` or `BLOCKED`, branch, commit SHA, integration status, tests,
warnings, and risks. If complete and merged, Ticket 57 is the next ticket.

## Answer

Implemented on `codex/ticket-56-parameter-search` and merged into
`codex/regime-aware-research-studio-migration`. Research Studio V2 now offers
the two explicit execution modes: selected configuration (exactly one identity-
matching trial) and bounded deterministic parameter search. The backend
normalises every domain against the Ticket 54 catalogue, rejects fixed or
inactive dimensions, excessive combinations, unready strict-replay data, and
insufficient warm-up before execution, and returns an immutable review with
fixed/search parameters, benchmark/data/configuration identities, budget,
validation plan, seed, work, and storage estimates.

Search jobs are project-scoped and persisted in the existing `SqliteStudioRunStore`
with resumable/cancellable lifecycle, deterministic family/request/cache
identities, per-trial checkpoints, failures, and canonical Grid Lab evidence.
Selected and searched trials both use the same `compute_gridlab_run_evidence`
execution path; incomplete or cancelled jobs never become winner-eligible.
V2 includes typed API/client contracts, execution/review UI, job refresh and
cancel controls, and the production bundle.

Evidence: Ticket 56 planner/API/store tests passed 7, including preview,
durable start, project-scoped listing/get/cancel, and refresh reattachment;
affected V2 Vitest passed 42 and TypeScript typecheck/build passed; Ruff passed
on changed Python files; OpenAPI was regenerated for both Studio frontends.
The execution editor exposes discrete values and numeric start/stop/step or
resolution domains with unit, scale, and mapping, and the review promotes
benchmark, seed, accounting, cost, execution/venue, and storage facts to
first-class fields. Existing archive-backed engine tests remain blocked in this
workstation by the known Windows permission-denied partitions (not a Ticket 56
failure). The complete baseline gate was not requested.

Hardening and live E2E evidence (2026-08-29): the backend was restarted from
`codex/regime-aware-research-studio-migration`, and the four Ticket 56 routes
were confirmed in live OpenAPI. The preview and durable worker now carry engine
and Studio build identities; a worker refuses to execute when the rebuilt plan
no longer matches the stored family identity. Selected ranges are persisted on
the canonical run request, so a strict sub-range cannot silently expand to the
full verified archive interval. The review explicitly shows execution mode,
risk/constraint values, safety gates, state-action policy, and engine/build
identity. The V2 client maps a missing Ticket 56 route on an older backend to an
actionable restart message and uses the shared inline error styling.

The Windows archive writer now uses an archive-local `.staging` directory with
inherited archive permissions instead of system-temp child directories. The
selected SOLEUR archive tree was repaired narrowly (63 partitions readable);
other symbol trees remain isolated because their ACLs were not broadly changed.
The live bounded project `30aad0a6-6871-4468-8eac-298fc025700e` completed both
execution modes through the canonical engine: selected configuration job
`5edab723-8b31-4440-8b1e-e7fe4af7828c` completed 1/1 with computed evidence, and
parameter search job `b31b81e6-c963-492d-94ea-6e6c1f544e2f` completed 2/2 with
computed evidence and no failed trials. Focused planner tests (8), client
tests (2), Ruff, typecheck/build, and the Research V2 Playwright shell smoke
test passed. A full archive test can still fail on untouched symbols when the
workstation denies their partitions; cancellation remains cooperative between
trials, and long ranges now produce a conservative work/runtime warning.

## Reopened — 2026-08-30 closure cleanup

Tickets 64–66 are implemented and merged. Their focused evidence closes the
durable-lifecycle, benchmark-comparability, parameter-domain, cache, repository,
and executed-identity defects found after the original Ticket 56 implementation.
Ticket 67 will not be implemented as a separate qualification project by user
decision. Before Ticket 57 starts, Ticket 56 needs one bounded consistency pass
over the already-implemented workflow.

The accumulated Tickets 52–66 backend run collected 134 tests and exposed four
failures:

1. `test_ticket52_research_projects.py` still expects the generic project PATCH
   route to write `references.data`, which Ticket 53 intentionally forbids in
   favor of the verified data-selection binding endpoint. Update the old test;
   do not weaken the Ticket 53 guard.
2. `test_ticket55_benchmark_registry.py` compares an exact persisted `Decimal`
   metric with a float. Assert the exact internal decimal contract or serialize
   through the API boundary; do not convert durable accounting evidence to
   binary float merely to satisfy the old assertion.
3. The fixed-grid and legacy-price-drift benchmark producer forwards Pydantic
   `Decimal` fee rates into Grid Lab's float-valued `FeeConfig`, causing
   `float * Decimal` in `FeeModel.fee`. Normalize numeric benchmark inputs once
   at the Studio-to-canonical-engine adapter boundary, preserving Decimal use in
   identities, persistence, and accounting evidence.
4. The buy-and-hold accounting test compares Decimal output through a float
   `pytest.approx`. Assert with Decimal-compatible expectations while retaining
   the independent acquisition and terminal-disposal hand calculation.

### Luna implementation boundary

- Touch only the narrow benchmark adapter, the four stale/failing tests, and
  Ticket 56 evidence/bookkeeping. Do not build Results, ranking, candidate
  handoff, archive repair, or any Ticket 67 matrix.
- Add a regression proving both `fixed_grid` and `legacy_price_drift` execute
  through the real canonical engine with schema-validated Decimal costs and
  return finite economic evidence.
- Keep exact Decimal values in backend models, identities, SQLite payloads, and
  benchmark accounting. Convert only fields consumed by Grid Lab dataclasses
  whose declared contract is float.
- Read canonical engine accounting from its nested `metrics` result at the
  adapter boundary so `final_equity` and `fees_paid` are not lost while
  preserving the Studio benchmark result contract.
- Preserve the Ticket 53 verified data-binding authority and all Ticket 64–66
  fail-closed semantics.
- Run the four previously failing tests first, then the complete focused
  Tickets 52–66 backend set once. Run Ruff on touched Python files and Research
  Studio V2 typecheck, unit tests, and production build. The prior live Ticket
  56 selected/search job evidence remains valid; do not repeat archive download,
  full-scale research, or the abandoned Ticket 67 qualification matrix.
- After all checks pass, mark every Ticket 56 acceptance criterion complete,
  restore `Status: resolved`, and append exact commands/results plus remaining
  environmental warnings. Only then is Ticket 57 unblocked.

### Closure branch and handoff

- Integration base: `codex/regime-aware-research-studio-migration`, containing
  merged Tickets 64–66.
- Feature branch: `codex/ticket-56-closure-cleanup`.
- Commit message: `fix(research): close ticket 56 consistency gaps`.
- Luna may perform the bounded adapter/test cleanup. The main agent must review
  the Decimal-to-float engine boundary, economic assertions, final diff, and
  Ticket 57 readiness decision before merge.

## Answer — 2026-08-30 closure cleanup

COMPLETE. Ticket 56 is resolved on `codex/ticket-56-closure-cleanup`. Tickets
64–66 remain implemented and merged into
`codex/regime-aware-research-studio-migration`; Ticket 67 remains `wontfix` by
user decision. No Ticket 57 implementation was started.

The cleanup repaired the stale Ticket 52 project test, kept the Ticket 53
verified data-binding guard unchanged, and normalized the Studio-to-Grid-Lab
benchmark adapter. Decimal values remain authoritative in request models,
identities, cache keys, SQLite payloads, and accounting evidence. Only the
float-contract engine fields are converted at one adapter helper boundary, with
non-finite values rejected before conversion. The adapter also now reads
canonical `final_equity` and `fees_paid` from the engine's nested `metrics`
object. FeeModel itself was not changed.

Acceptance evidence:

- The four pinned regressions failed before the cleanup for the documented
  reasons and passed afterward: `4 passed`.
- The complete requested Tickets 52–66 backend command passed: `134 passed`.
- Ruff on all four touched Python files passed: `All checks passed!`.
- Research Studio V2 typecheck passed; V2 unit tests passed `47` tests across
  `9` files.
- The isolated V2 production build passed with Vite and emitted `3` files into
  a temporary output directory. The configured repository distribution was
  restored after an initial output-directory forwarding mistake; the unrelated
  generated CSS change remains unstaged.
- `git diff --check` passed.

The real canonical-engine regression used bounded daily synthetic candles and
schema-validated Decimal maker/taker costs of `0.001`. The independent economic
outputs were:

| benchmark | total_return | final_equity | max_drawdown | fees_paid |
| --- | ---: | ---: | ---: | ---: |
| `fixed_grid` | `0.14422403121248495` | `286.05600780312125` | `-0.007813963548075264` | `1.2135000000000002` |
| `legacy_price_drift` | `0.16522861178160664` | `291.30715294540164` | `-0.015542658946768035` | `2.391518627769777` |

For the same fixed-grid replay, removing costs changed final equity from
`286.05600780312125` with `1.2135000000000002` fees to
`287.2695078031212` with `0.0` fees. This is material economic sensitivity,
not an identity-field echo. Both request models remained unchanged after
execution and all returned economic values were finite.

Warnings are limited to existing Pydantic schema-shadowing and
FastAPI/Starlette deprecation warnings, plus the workstation's known
permission-denied temporary-directory and missing-Conda-profile warnings.
Archive data, temporary directories, the unrelated generated CSS change, and
unstaged user work were preserved. The complete historical baseline gate,
archive acquisition, full-scale research runs, and Ticket 67 restart/browser
matrix were intentionally not run.

Ticket 57 is now `ready-for-agent` and is the next frontier. Ready for
main-agent review and merge; this branch does not merge the integration branch.
