# 65 — Restore benchmark economic comparability and cache identity

**What to build:** Make project benchmarks economically comparable to the
regime-aware run and safely reusable only when their complete backend-owned
identity and evidence are still valid.

**Blocked by:** 64 — Repair durable research-job lifecycle and reviewed-plan
execution.

**Status:** resolved (2026-08-29)

## Why this ticket exists

The buy-and-hold benchmark currently charges acquisition costs but marks its
remaining base holdings at the final close without comparable terminal disposal
costs. Benchmark requests also seal literal engine/build labels rather than the
actual running versions. Search admission checks that a benchmark selection
exists, but not that all selected artifacts are completed, eligible, compatible,
and bound to the same project assumptions. Global active-job reuse can also
collide with project ownership.

Together these defects can overstate benchmark performance, reuse stale
economic evidence, or admit a research run without a complete comparison set.

## Required behaviour

- Define buy-and-hold using the canonical lifecycle: acquire the base asset at
  activation under declared costs, hold it, then perform terminal disposal at
  the evaluation boundary under comparable declared costs.
- Report acquisition and terminal-disposal prices, slippage, fees, base
  holdings, quote proceeds, and final equity without double-counting.
- Replace repeated unvalidated financial/provenance dictionaries at this seam
  with typed backend records for allocation, holdings, costs, execution, venue,
  metrics, and provenance. Preserve compatible API serialization while making
  required economic fields explicit.
- The declared quote allocation and starting holdings must remain identical to
  the primary run's comparable assumptions.
- Bind benchmark identity to the actual engine version, backend build identity,
  schema identity, strategy kind, dataset/range, allocation, starting holdings,
  costs, execution assumptions, venue rules, and any other economically
  material input.
- Any material identity change is a cache miss. An optimistic project revision
  or presentation-only field must not create a different economic artifact.
- Search admission fails closed unless every selected artifact is present,
  completed, eligible, project-consistent, and mutually comparable on all
  required dimensions.
- Pending, failed, cancelled, historical/unverified, incompatible, or missing
  benchmark evidence produces an exact actionable reason and cannot enable
  research execution.
- Reusing an immutable completed artifact across projects is allowed only when
  the artifact's economic identity is identical and the new project stores its
  own explicit binding/reference. Never attach a foreign project's active job
  object to another project.
- If an identical job is active for another project, either queue a project-
  local durable binding that safely waits for the immutable artifact or create a
  project-local job according to the declared policy. The API must never return
  foreign project jobs in a project response.
- Preserve historical/unverified artifacts in audit storage but never surface
  them as active project benchmarks without an explicit matching project
  binding and eligibility.

## Acceptance criteria

- [x] A deterministic hand calculation proves acquisition and terminal disposal
      fees/slippage and final equity for buy-and-hold.
- [x] Changing a material cost, venue, dataset, range, engine, build, or schema
      input produces a cache miss.
- [x] Identical completed evidence can be reused through a new project-owned
      binding without recomputation or ownership leakage.
- [x] An active identical job in another project cannot be returned or attached
      as that project's job.
- [x] Search preview and start both fail closed for missing, pending, failed,
      cancelled, ineligible, unverified, or incompatible benchmark artifacts.
- [x] A fully completed compatible selection admits both Ticket 56 execution
      modes.
- [x] Error messages identify the specific benchmark and failed comparability
      dimension.
- [x] Regression tests replace the acquisition-only expectation rather than
      preserving incorrect accounting.

## Required verification

- Add numerical property/regression tests for zero and non-zero acquisition and
  disposal costs, including exact base/quote accounting.
- Add cache-identity tests that vary each economically material dimension one at
  a time and prove presentation/revision changes do not affect the artifact.
- Add two-project tests for completed artifact reuse, simultaneous active jobs,
  project-scoped listing/detail/cancel, and foreign-reference rejection.
- Add route-level admission tests for every non-comparable artifact lifecycle.
- Run one bounded real-backend buy-and-hold benchmark and compare its reported
  terminal accounting with an independently calculated expected result.

## Non-goals

- Do not add new benchmark strategy families.
- Do not rank research candidates or weaken comparison gates.
- Do not repair archive permissions by deleting or replacing datasets.

## Agent, Git identity, branch, commit, and merge

The implementation worker may use GPT-5.6 Luna for bounded edits and tests. The
main agent owns the financial semantics, cache/provenance review, and final
acceptance.

For every Git operation, use only `usam.sersultanov@gmail.com`. Before committing,
verify `git var GIT_AUTHOR_IDENT` and `git var GIT_COMMITTER_IDENT` both contain
that exact email. Never use a corporate address and never bypass the hook.

- Integration base: `codex/regime-aware-research-studio-migration`, with Ticket
  64 merged
- Feature branch: `codex/ticket-65-benchmark-comparability`
- Required commit message: `fix(research): restore benchmark comparability`

Implement only Ticket 65, commit only ticket-owned changes, and provide focused
evidence to the main agent. Merge with `--no-ff` only after review.

## Completion report

Append an evidence-backed `## Answer` and report `COMPLETE` or `BLOCKED`, branch,
commit SHA, integration status, exact tests, hand-calculation evidence, warnings,
and remaining risks. If merged, Ticket 66 is next.

## Answer

Status: COMPLETE

Ticket 64 is confirmed merged into `codex/regime-aware-research-studio-migration`
at `0bc1eabd1f8bc5afef228e9b36f9a0a572eb6c47`. Work was completed on
`codex/ticket-65-benchmark-comparability`; the integration branch was not
merged here.

Implemented backend-owned typed benchmark records and sealed requests, exact
buy-and-hold acquisition plus terminal disposal accounting, actual GridLab and
Studio engine/build/schema identities, economic cache identity, project-scoped
durable jobs, completed-artifact reuse, and fail-closed comparison/search
admission (including worker-time revalidation). Historical and unverified
artifacts remain retained but cannot satisfy admission.

Evidence:

- `run_benchmark` now accounts for quote allocation, acquisition fee/slippage,
  acquired base, terminal disposal price/slippage/fee, net quote proceeds,
  final base/quote holdings, total fees, and terminal equity exactly once.
- Material cost, execution, venue, dataset, range, starting-holdings,
  configuration, engine, build, and schema changes miss cache; project revision
  and presentation metadata do not. Incomplete accounting metrics are
  explicitly ineligible for reuse or search admission.
- Tests cover completed reuse, simultaneous cross-project active jobs,
  project-scoped listing/detail/cancel, all required lifecycle refusals, both
  Ticket 56 modes, and exact actionable benchmark/dimension errors.
- A bounded real-backend run resolved 3,600 verified DOGEEUR candles through
  the backend data-binding path and replayed 12 candles without modifying the
  production archive.

Independent accounting for that run (EUR):

`buy = 0.04327 × (1 + 0.0002) = 0.043278654`; `base = (250 − 250 ×
0.001) / buy = 5770.7432398429027`; `sell = 0.04457 × (1 − 0.0002) =
0.044561086`; `gross = base × sell = 257.1505857945582`; `disposal fee =
gross × 0.001 = 0.2571505857945582`; `final quote/equity = gross − disposal
fee = 256.8934352087637`; total fees are `0.25 + 0.2571505857945582 =
0.5071505857945582`. These match the backend report to floating-point
serialization precision, with final base holdings `0`.

Warnings: the focused suite emits existing Pydantic schema-shadowing,
FastAPI/Starlette deprecation, and synthetic annualization-overflow warnings.
The default pytest temp root has ACL issues on this host, so final focused
tests used fresh repository-local basetemp directories; those temporary paths
were removed. No complete historical baseline gate or frontend suite was run
because Ticket 65 changes backend benchmark/research seams only.

Risks: the bounded real-backend evidence uses one existing verified snapshot and
12 replayed candles, so it validates the production loader and accounting seam,
not full-panel statistical conclusions. Ready for main-agent review and merge.

### Main-agent review follow-up (2026-08-29)

The review identified and repaired five additional fail-closed seams. Strategy
kind and strategy-specific parameters remain cache inputs but no longer make
otherwise identical benchmark families mutually incomparable. Completed and
reused buy-and-hold artifacts now reconcile their sealed fee/slippage rates,
acquisition quantity, terminal disposal, final holdings/equity, total return,
equity curve, and maximum drawdown. Admission compares the complete stored
identity to the identity recomputed from the sealed request. Unverified route
coverage now binds the actual historical artifact, and both Ticket 56 execution
modes are exercised through job creation.

Authoritative benchmark accounting remains `Decimal` through calculation and
SQLite persistence; the public API retains numeric presentation serialization.
The nonzero-starting-base return denominator includes the base holding's
activation value, preventing pre-existing base from being treated as free
capital.

Review verification:

- `python -m pytest gridlab-studio/tests/test_ticket56_parameter_search.py
  gridlab-studio/tests/test_ticket64_research_job_lifecycle.py
  gridlab-studio/tests/test_ticket65_benchmark_comparability.py -q` — 51 passed.
- `python -m ruff check` over all eight directly affected Python files — passed.
- `tools/verify.py` selected `fast`; version and architecture checks passed, but
  the static quality-baseline step reported inherited integration-branch
  formatting, lint, and typing findings across Ticket 64/runtime files as well
  as formatting/type findings in Ticket 65 files. The focused Ruff and behavior
  tests above are clean; the historical complete baseline was not rerun.
