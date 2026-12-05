# Adversarial review — backend panel resolution and the Ticket 17 → 18 → 20 eligibility chain

Review date: 2026-12-05 · Reviewer: independent read-only review · HEAD `e62362c`

## 1. Executive assessment

The backend owns panel membership, dataset selection, analysis-range admission,
1-minute→1-day resampling, and execution. No caller-supplied candles, panel data,
or ranges reach the **project** candidate decision. The Ticket 17 producer computes
every number from canonical engine executions and trade-ledger attribution.
`provenance.computed`, panel breadth, calendar completeness, and regime coverage
stay separate facts and separate gates. I found no path through which partial,
unverified, stale, or caller-controlled evidence becomes an eligible candidate in
the project flow, and no path from descriptive analysis data to strict replay
authority.

The chain fails closed, but it fails closed too broadly. I found **three confirmed
defects**:

| ID | Severity | Title |
|----|----------|-------|
| F1 | **High** | The project candidate decision cannot bind any real Ticket 17 artifact to Ticket 16: wrong artifact key, and Ticket 16 and Ticket 17 derive development identities under different policies |
| F2 | **Medium** | Panel-robustness job failures are always `RESUMABLE`. A failed job blocks identical resubmissions and is re-executed on every restart with no limit |
| F3 | **Low** | A partially populated final development day is silently dropped and the calendar is still reported as complete |

F1 means that **no Search trial can become `ELIGIBLE` through
`GET /api/studio/research/projects/{id}/candidates` with real artifacts, whatever
its evidence**. This is fail-closed, so no unearned eligibility is granted. However,
the current `NO_ELIGIBLE_CANDIDATE` posture is overdetermined by plumbing, and the
rejection reasons shown to the operator are partly wrong. The unit tests that show
an eligible path inject a synthetic artifact shape that the real producer never
emits, and they also mock `decide_search_candidates`.

## 2. Reviewed state

- Repository: `C:\Users\W4TV5V8\PROJECTS\Codex\backtester`
- Branch: `main`
- HEAD: `e62362cf13ec1add270a53720b3e90621687a84e` — `docs: add verified replay remediation tickets`
- Date: 2026-12-05
- `git status --short` at start and end of the review showed only these untracked
  files, none of which the review touched or depends on:
  - `.github/`
  - `knowledge/indexes/candidate-requirements.html`
  - `knowledge/indexes/candidate-requirements.md`
- Repository-instruction deviations:
  - `tools/copilot_context.ps1` and `docs/agents/copilot-takeover.md` do not exist
    in this checkout, so they could not be run or read.
  - `AGENTS.md`'s "current state (2026-08-02)" is historical. The map shows Tickets
    46, 49, 50, 51, 61, 100–103, 113, 116, and 118 as resolved, and V1 Studio as
    retired in favour of `gridlab-studio/frontend-research-v2`.

## 3. Scope and implementation status

| Ticket | Status on this branch (evidence: ticket file and code) |
|---|---|
| 17 | Producer implemented. The map records no full-scale candidate-specific production artifact; historical economics were invalidated by Ticket 100. Unfinished scope, not a defect. |
| 18 | Project decision implemented (`research_candidate_decision.py`), using backend-stored Ticket 16/17 artifacts only. F1 affects it. |
| 20 | `HoldoutFreeze.from_candidate_handoff` exists in the engine. No backend caller was found. The Studio holdout lifecycle (`research_holdout_lifecycle.py`) is advisory and metadata-only. |
| 45 | Producer stages implemented. No literal economic constants were found in the traced code. |
| 46 | Backend panel resolution, resampling, and durable job wiring implemented. F2 and F3 affect it. |
| 49 | Analysis-range admission and the sub-daily-gap policy implemented. F3 sits at the boundary of this policy. |
| 102 / 113 / 118 | Execution-identity binding, fold-selection contract, and the 44-month calendar (2023-04-01 → dev end 2026-02-01 → source end 2026-12-01) implemented. F1 is in the Ticket 102 binding. |
| 114 | Proposal only. Historically exposed ranges are not yet prevented from qualifying as unseen holdout. |

## 4. Execution-path overview

1. **Unbound Studio request.**
   - `POST /api/studio/panel-robustness/jobs` (`gridlab-studio/backend/app.py:5271-5292`)
     rejects a caller-supplied `candidate_binding` with HTTP 400 and resolves the
     request against the archive with `candidate_calendar=False`.
   - `_create_or_reuse_panel_robustness_job` (`app.py:5295-5345`) deduplicates by
     `identity.cache_key` under `_JOB_CREATION_LOCK`:
     - `QUEUED`, `RUNNING`, or `RESUMABLE` → returns the existing job.
     - `COMPLETED` → creates a new `CACHED` copy.
     - Otherwise → creates `QUEUED` and dispatches through the shared heavy-capacity
       leases in `SqliteStudioRunStore` (`app.py:420-505`).
2. **Candidate-bound request.**
   - `POST .../search-jobs/{job_id}/trials/{ordinal}/robustness-job` calls
     `_resolve_candidate_panel_binding` (`app.py:3293-3346`), then
     `bind_candidate_panel_job` (`research_candidate_binding.py:340-433`).
   - `bind_candidate_panel_job` rebuilds the effective configuration, checks engine
     parity, freezes the Ticket 113 fold-selection candidate pool, and resolves the
     candidate calendar.
   - The route returns HTTP 409 unless `calendar_readiness.status == "ready"`.
3. **Resolution** (`panel_robustness_jobs.py`).
   - `_resolve_candidate_calendar` (117-429) uses `analysis_ranges` only and never
     substitutes strict ranges.
   - It requires coverage of the whole source window (development plus holdout) and
     requires at least 4 of the 5 canonical `PANEL_SYMBOLS` plus the proposed symbol.
     These are not the ten `FROZEN_EUR_SYMBOLS`.
   - It chooses the window with maximum canonical breadth, then the latest end.
   - Identity (`identity_for`, 641-709) hashes the configuration, contract, symbols,
     window, producer, per-symbol archive partition identities, and the binding.
4. **Execution** (`app.py:1514-1662`).
   - Re-resolves against the current archive and refuses the job if the identity
     changed.
   - Calls `build_panel_robustness_base` (`panel_robustness_jobs.py:873-1038`). This
     creates development-only analysis snapshots ending at `development_end` (holdout
     values are never read) and resamples them with `resample_panel_minutes` (712-870).
   - Then runs `service.run_panel_robustness_evidence` → `panel_regime_adverse_evidence`
     (`gridlab/src/gridlab/research/panel_robustness.py:1361-2035`).
   - Outcomes:
     - Success → `COMPLETED`/`SEALED`.
     - `EvidenceCancelled` → `CANCELLED`.
     - Any other exception → `RESUMABLE` (F2).
5. **Producer.**
   - Per-symbol canonical walk-forward runs.
   - A proposed-symbol primary run with ledger attribution into past-only regime cells.
   - Separate adverse-execution engine runs.
   - `provenance.computed = not unverified` (1810-1812).
   - `gates.regime_coverage_complete`, `regimes.calendar_coverage_complete`, and panel
     breadth are distinct facts (1886-1888, 1952-1956, 1860-1876).
   - The artifact carries per-symbol `data_window_contracts` (1816), **not** a single
     top-level `data_window_contract`.
6. **Ticket 18 decision.**
   - `GET /projects/{id}/candidates` (`app.py:3560-3800`) loads the server-stored
     Ticket 16 artifact and the latest `COMPLETED` panel job for the bound cache key,
     builds the Ticket 17 envelope (3720-3757), and calls `decide_search_candidates`.
   - `_ticket17_reasons` (`research_candidate_decision.py:222-297`) requires:
     - binding identities
     - an execution identity equal to Ticket 16's
     - an equal development dataset identity
     - computed provenance
     - every manifest gate `PASSED` (`evaluate_gate_matrix`)
7. **Ticket 20.** No backend route turns a Ticket 18 outcome into a `HoldoutFreeze`.
   The Studio V2 client calls `/candidates`, `/candidates/decision`, and
   `/candidates/handoff`, and renders backend decisions.

## 5. Confirmed findings (by severity)

### F1 — High — The project candidate decision cannot bind a real Ticket 17 artifact to Ticket 16

**Locations**

- `gridlab-studio/backend/app.py:3736-3756`: the envelope reads
  `raw.get("data_window_contract")`.
- `gridlab/src/gridlab/research/panel_robustness.py:1490,1816`: the producer emits
  only `data_window_contracts` (a per-symbol dict).
- `gridlab-studio/backend/research_candidate_decision.py:243-283`: requires
  - `binding.development_dataset_identity` and `binding.development_range_identity`
    equal to `development.derived_*`
  - `identity.execution_configuration_identity` equal to Ticket 16's
  - `identity.development_dataset_identity` equal to `derived_dataset_identity`
- `gridlab-studio/backend/app.py:3699-3702`: `derived_dataset` comes from Ticket 16's
  `development_dataset_identity`.
- Ticket 16 identity inputs:
  - `research_ticket16_producer.py:33` (`DEVELOPMENT_INTERVAL_POLICY = "ticket16-production-strict-snapshot/v1"`)
  - `research_ticket16_producer.py:176-196` (strict snapshot at `selection.interval`,
    origin `selection.dataset_identity`)
- Ticket 17 identity inputs:
  - `panel_robustness.py:284-285` (policy = panel `contract_identity`/kind)
  - `panel_robustness.py:319-337` (origin = archive `source_dataset_id`, records =
    resampled 1d bars)
  - `panel_robustness.py:931-939` (execution identity hashes this development identity)
- `gridlab/src/gridlab/research/development_holdout.py:189-214`: `_slice_identity`
  hashes the source identity, the derivation policy, and the records.

**Trigger.** Any trial reaches the project decision with a `COMPLETED` candidate-bound
panel job.

**Failure scenario.**

1. A trial passes every Ticket 16 gate and the DSR.
2. Its candidate-bound Ticket 17 job completes with `provenance.computed = true` and
   every gate `PASSED`.
3. `raw_development` is `{}`, so the binding's `development_dataset_identity` and
   `development_range_identity` are `None`.
4. `_ticket17_reasons` appends "Ticket 17 backend binding development_dataset_identity
   does not match ..." and the same for the range.
5. Separately, `artifact.identity.development_dataset_identity` is derived under a
   different origin, policy string, and record set than Ticket 16's. It therefore
   cannot equal `derived_dataset_identity`.
6. The Ticket 17 execution identity hashes that development identity, so it cannot
   equal Ticket 16's.
7. Result: every trial is rejected with at least four Ticket 17 identity reasons.

**Observed versus required.**

- Observed: the Ticket 17→18 binding can never pass with real artifacts.
- Required: a genuinely bound, computed, gate-passing Ticket 17 artifact for the same
  candidate and development data must be able to satisfy the binding. Rejection
  reasons must name the actual failing evidence.

**Consequences.**

- Research integrity: none was weakened, because the failure is fail-closed.
- Operational and decision impact is serious:
  - Ticket 18/20 can never produce a candidate.
  - `NO_ELIGIBLE_CANDIDATE` cannot be attributed to the evidence.
  - Operators see misleading identity-mismatch reasons beside or instead of real gate
    failures.
- Two separate defects need fixing: the artifact key, and the cross-ticket
  development-identity contract.

**Evidence.**

- Reproduced (key half). A real producer artifact
  (`panel_regime_adverse_evidence(panel_base())`, fixture candles, canonical engine)
  has top-level keys without `data_window_contract`. The route's derived
  `raw_development` is `{}`. The per-symbol development `derivation_policy` is
  `calendar-slice-from-walk-forward-fold-geometry/v2` (fixture path), which differs
  from Ticket 16's `ticket16-production-strict-snapshot/v1`. Command in §8.
- Static trace (identity half). Both identities go through `_slice_identity`, which
  hashes the policy and origin. The two producers pass different constants and
  records, so equality is impossible.
- The test that reaches an eligible outcome
  (`gridlab-studio/tests/test_ticket60_candidate_handoff_route.py:706-718, 822-846`)
  injects a hand-written top-level `data_window_contract` and monkeypatches
  `decide_search_candidates`. It is shape-only evidence for this seam.

**Proposed regression test.** In `gridlab-studio/tests/`:

1. Seal a real (reduced-scale) candidate-bound panel artifact from the real producer.
2. Seal a Ticket 16 artifact for the same trial over the same development calendar.
3. Call the real `GET /projects/{id}/candidates` without mocking
   `decide_search_candidates`.
4. Assert that no `Ticket 17 backend binding development_*` or
   `execution configuration identity does not match` reason appears.
5. Assert a mismatched-trial control still produces those reasons.

**Recommended correction.**

1. Read the proposed symbol's development contract from
   `raw["data_window_contracts"][proposed_symbol]` (or have the producer emit an
   explicit `evidence_binding.development_range_identity`).
2. Define one cross-ticket development identity contract. Either:
   - Ticket 17 binds to Ticket 16's development identity as an explicit declared
     input and records its own analysis-series identity separately; or
   - The decision compares a shared source-range identity plus each ticket's declared
     derivation.

   Document the choice in an ADR. Do not relax the comparison to `None`-tolerant.

### F2 — Medium — Panel job failures are always `RESUMABLE`: identical resubmissions are blocked and failures are re-executed on every restart

**Locations**

- `gridlab-studio/backend/app.py:1646-1662`: every non-cancellation exception saves
  `status="RESUMABLE", phase="FAILED"`.
- `app.py:324`: `RESUMABLE` counts as resume-eligible.
- `app.py:5300-5306`: dedup returns the existing resume-eligible job **without
  dispatching it**.
- `app.py:486-497`: the executor's `finally` releases the capacity lease, setting it
  to `RELEASED`.
- `gridlab-studio/backend/studio_runs.py:2204-2210, 2263-2268`: startup recovery
  re-queues any `RESUMABLE` job whose lease is `RELEASED`.
- Comparison: the benchmark executor (`app.py:1811-1818`) marks `ValueError`/`KeyError`
  as terminal `FAILED`.

**Trigger.** Any exception in `_execute_panel_robustness_job`. Examples:

- deterministic `ValueError`s such as archive identity drift after admission
  (`app.py:1555-1558`)
- a blocked candidate calendar (`app.py:1559-1567`)
- producer rejections
- transient I/O errors

**Failure scenario** (reproduced):

1. The job fails with `ValueError` → `RESUMABLE`/`FAILED`; the lease is released.
2. The operator resubmits the identical request and receives the **same dead job**.
   It is never dispatched, so the producer is not called.
3. Every Studio restart re-queues and re-executes the failure (producer calls 1 → 2
   → 3 across two restarts), with no attempt counter or limit.
4. For failures late in a ~139 s+ computation, each restart repeats the whole heavy
   run and takes the shared heavy-capacity slot.

**Observed versus required.**

- Observed: no terminal failure state, no in-process retry, unbounded retries across
  restarts.
- Required (Ticket 46 acceptance; `AGENTS.md` "resumable, identity-bound, cancellable,
  restart-safe, and bounded"):
  - Deterministic failures become terminal `FAILED`, so a corrected resubmission
    creates a new job.
  - Resumable failures have a bounded retry policy.
  - Resubmission of a resumable job re-dispatches it.

**Consequence.** Operational only. Evidence is never sealed from a failed run, so
integrity is preserved. The operator can unblock the cache key only through `cancel`.

**Evidence.** Reproduced with a script that replicates the existing
`test_ticket46_panel_job_cancellation_and_resume_are_durable` fakes, using an isolated
temporary database and a producer that raises `ValueError` (§8). Output:
`after failure: RESUMABLE FAILED ... producer calls: 1`;
`resubmit same id: True status: RESUMABLE producer calls: 1`;
`after restart 1: RESUMABLE producer calls: 2`; `after restart 2: RESUMABLE producer calls: 3`.

**Proposed regression test.** In `test_ticket46_panel_robustness_jobs.py`:

1. Make the producer raise `ValueError`.
2. Assert the job reaches `FAILED`.
3. Assert that an identical POST creates a new job id.
4. Assert `resume_local_research_jobs()` does not call the producer again.
5. In a second case with a transient error (`OSError`), assert a bounded attempt count
   and that resubmission re-dispatches.

**Recommended correction.** Classify panel failures as the benchmark executor does:
`ValueError`/`KeyError`/identity drift → `FAILED`. Persist an attempt count on
`RESUMABLE`, and make the dedup branch re-dispatch (`_dispatch_heavy_job`) a
`RESUMABLE` job whose lease is `RELEASED`.

### F3 — Low — A partial final development day is silently dropped while the calendar is reported complete

**Locations**

- `gridlab-studio/backend/panel_robustness_jobs.py:767-773`: the bucket is dropped
  when `bucket_start + 1d >= end` and the count is below 1440.
- `panel_robustness_jobs.py:792`: `coverage_complete = not missing_bucket_starts`.
- `panel_robustness_jobs.py:928-948`: `end` is `development_end`, a UTC month
  boundary.
- `gridlab/src/gridlab/research/development_holdout.py:307-320`: development gaps come
  only from `missing_bucket_starts`.

**Trigger.** The last UTC day before `development_end` (for example 2026-01-31 under
Ticket 118) has between 1 and 1439 admitted minutes. Because the window always ends on
a day boundary, a "trailing partial bucket" can only come from missing data, never
from window truncation.

**Failure scenario.** The source has 1439 minutes, or just 1 minute, on the final day.
The daily bar is removed. The day is not in `missing_bucket_starts`, and
`sub_daily_gap_days` and `sub_daily_gap_minutes` are not incremented. As a result,
`coverage_complete`, development calendar completeness, and
`regimes.calendar_coverage_complete` all stay `true`. The same gap on any other day
emits a bar and is counted, and a zero-minute final day is reported missing. So more
data on the final day produces less disclosure.

**Observed versus required.**

- Observed: an undisclosed one-day hole at the end of the final fold.
- Required (`AGENTS.md`: gaps "explicitly" reported; Ticket 49: tolerated absence is
  "quantified and visible"): the day is emitted with sub-daily gap accounting like
  middle days, or recorded as a gap visible to the calendar gate.

**Consequence.** Small but undisclosed truncation of the last test fold's evidence. It
also creates an inconsistent coverage classification. Ticket 49 explicitly said to
"keep the trailing final-partial-bucket drop policy unchanged". The defect is that this
policy is unreachable except through a data gap, and it bypasses gap accounting.

**Evidence.** Reproduced by calling `resample_panel_minutes` directly (§8). With the
final day at 1439 minutes, or at 1 minute: records cover only days 1–2,
`missing: []`, `complete: True`, `dropped: 2025-01-03`, `subgap_days: 0`. With a
middle day at 1439 minutes: three records and `subgap_days: 1`. The existing test
`test_ticket49_partial_day_emits_daily_bar_with_gap_tracking` covers only a middle day.

**Proposed regression test.** In `test_ticket46_panel_robustness_jobs.py`, build three
days with a final day of 1439 minutes. Assert either that a final bar is emitted with
`sub_daily_gap_days == 1`, or that the day appears in a disclosed gap list that makes
the development calendar incomplete.

**Recommended correction.** When `end` is aligned to the target bucket, treat a short
final bucket like any other day (Ticket 49 policy). Reserve `drop` for windows whose
`end` actually truncates a bucket. Whenever it fires, also feed
`dropped_partial_bucket_start` into the calendar facts consumed by `split_records`.

## 6. Unresolved questions and known unfinished scope

### Unresolved questions (not confirmed defects)

1. **Legacy caller-controlled eligibility artifact.** `POST /api/research/candidate-selection`
   (`app.py:5780-5805`) accepts caller `ticket16_artifact`, `ticket17_artifact`,
   `dataset_identities`, and candle records. `select_candidates`
   (`gridlab/src/gridlab/research/candidate_selection.py:630+`) validates self-declared
   fields and recomputable hashes. A caller who reproduces the deterministic execution
   identities might obtain `ELIGIBLE_FOR_TICKET_20_HANDOFF`. Not demonstrated: the
   legacy test shows fixture artifacts are rejected on execution identity. Also:
   - `HoldoutFreeze.from_candidate_handoff` has no backend caller.
   - The V2 client does not call this route.

   Treat it as advisory output. Consider deprecating or relabelling it so it cannot be
   mistaken for a backend decision.
2. **Snapshot versus admitted partition identity.** The job identity hashes archive
   metadata partition identities. The actual `create_analysis_snapshot` partition
   identities feed only the evidence identities (`panel_robustness_jobs.py:929-948`) and
   are not compared with the admitted set. An archive change between re-resolution
   (`app.py:1547-1558`) and snapshot creation could produce evidence from different
   partitions under the admitted cache key. No concrete trigger was reproduced.
3. **Missing `partitions` key.** `_resolve_candidate_calendar`
   (`panel_robustness_jobs.py:202-208`) marks a symbol uncovered for an empty partition
   overlap only when `partitions` is a list. The production archive always emits a list
   (`gridlab/src/gridlab/data/binance_panel.py:257`), so this matters only for
   non-production metadata.
4. **Sub-daily gaps are not gated.** `sub_daily_gap_days` and `sub_daily_gap_minutes`
   are disclosed but feed no hard gate. This matches the Ticket 49 decision. The
   question is whether a materiality threshold is required before promotion.
5. **Holdout-range reuse** (Ticket 114 proposal). A previously exposed range can still
   be classified as an unseen holdout.

### Known unfinished scope (not defects)

- No full-scale, candidate-specific, production Ticket 17 artifact exists (map
  posture: `NO_ELIGIBLE_CANDIDATE`). F1 means one could not currently be admitted
  anyway.
- No backend Ticket 20 freeze route. The holdout lifecycle is metadata-only.
- The five-symbol research panel (`panel_constants.PANEL_SYMBOLS`, required 4) versus
  the ten-symbol archive (`binance_panel.FROZEN_EUR_SYMBOLS`) is handled correctly in
  the traced code. Resolution iterates over `PANEL_SYMBOLS` plus the proposed symbol.
- Archive-wide status: candidate-calendar readiness is computed per symbol from
  `analysis_ranges`, so a blocked unrelated symbol does not block a clean one. Panel
  breadth still requires 4 of the 5 canonical symbols, by design.
- Descriptive versus strict data: the panel path uses analysis snapshots only for
  analysis evidence. Ticket 16 uses the strict snapshot API
  (`research_ticket16_producer.py:316-397`). No path was found where analysis
  availability grants strict replay.

## 7. Test coverage assessment

| Area | Coverage | Kind |
|---|---|---|
| Resampler determinism, identity, middle-day gap, zero-minute day, duplicates | `test_ticket46_panel_robustness_jobs.py:492-570, 1361-1560` | Behavioural (synthetic candles); **final-day gap uncovered** (F3) |
| Durable cancel and restart resume | `test_ticket46...:833-950` | Behavioural with faked resolver and producer; asserts resumption of a forced `RESUMABLE`; **no failure-classification or bound test** (F2) |
| Production loader → `computed=true` and config sensitivity | `test_ticket46...:952-1110, 1294-1360` | Reduced-scale canonical execution |
| Producer computed/incomplete, gates, regime separation | `gridlab/tests/test_ticket17_panel_robustness.py` | Canonical engine over `ticket17_panel_fixture` candles (fixture data, real execution) |
| Ticket 18 decision policy | `test_ticket60_candidate_decision_policy.py` | Unit tests over hand-built artifacts |
| Project `/candidates` route → eligible | `test_ticket60_candidate_handoff_route.py:670-900` | **Shape-only**: invented top-level `data_window_contract`, mocked `decide_search_candidates` (F1 escaped here) |
| Legacy candidate-selection route | `test_ticket18_candidate_selection_api.py` | Route-level; fixture artifacts rejected |

The proposed regression tests are listed under each finding. The most valuable is an
**unmocked real-artifact Ticket 16 + 17 → `/candidates` integration test** (F1), which
is the only kind of test that can show the chain is satisfiable.

## 8. Commands run, results, limitations

All commands ran from the repository root. No repository file other than this report
was written.

1. `git --no-pager status --short`, `git rev-parse HEAD`, and `git branch --show-current`
   → state in §2.
2. **F3 reproduction:** `@'...'@ | .\.venv\Scripts\python.exe -`. The script imported
   `backend.panel_robustness_jobs.resample_panel_minutes` and
   `gridlab.core.models.Candle` (with `sys.path` `gridlab-studio` and `gridlab/src`),
   built days 2025-01-01..03 with the final day at 1439 minutes and then at 1 minute,
   and a control with a middle day at 1439 minutes. The contract was
   `final_partial_bucket_policy=drop`. Output:
   ```
   last day 1439 min records: ['2025-01-01', '2025-01-02'] missing: [] complete: True dropped: 2025-01-03T00:00:00+00:00 subgap_days: 0
   last day 1 min records: ['2025-01-01', '2025-01-02'] missing: [] complete: True dropped: 2025-01-03T00:00:00+00:00 subgap_days: 0
   middle day 1439 min records: ['2025-01-01', '2025-01-02', '2025-01-03'] complete: True subgap_days: 1
   ```
3. **F2 reproduction:** an inline script with `GRIDLAB_STUDIO_DATABASE` set to a
   temporary file under `%TEMP%\f2repro` (deleted afterwards). It patched
   `resolve_panel_robustness_request`, `build_panel_robustness_base`, and the repository
   factory as the existing Ticket 46 test does, and replaced
   `service.run_panel_robustness_evidence` with a function that counts calls and raises
   `ValueError`. It then POSTed `/api/studio/panel-robustness/jobs`, POSTed the same
   request again, and called `resume_local_research_jobs()` twice. Output:
   ```
   after failure: RESUMABLE FAILED ValueError: deterministic producer rejection producer calls: 1
   resubmit same id: True status: RESUMABLE producer calls: 1
   after restart 1: RESUMABLE producer calls: 2
   after restart 2: RESUMABLE producer calls: 3
   ```
4. **F1 reproduction (key half):** an inline script ran
   `panel_regime_adverse_evidence(panel_base())` from `gridlab/tests/ticket17_panel_fixture.py`
   (11.1 s, canonical engine on fixture candles). Output:
   ```
   top-level keys: ['adaptation', 'concentration', 'data_window_contracts', 'economics', 'execution_policy', 'gates', 'identity', 'invariants', 'method', 'methodology', 'panel', 'provenance', 'regimes', 'schema', 'stress', 'studio_seam']
   has data_window_contract: False | has data_window_contracts: True
   route-derived development: {}
   per-symbol development derivation_policy: calendar-slice-from-walk-forward-fold-geometry/v2
   ```
5. `.\.venv\Scripts\python.exe -m pytest gridlab-studio/tests/test_ticket46_panel_robustness_jobs.py -k "ticket49 or cancellation_and_resume" -p no:cacheprovider -W ignore`
   → `5 passed, 15 deselected in 7.03s`. This confirms the existing tests pass
   despite F2 and F3.

**Limitations**

- No full-scale production panel computation was run, and no real production
  Ticket 16 artifact was produced.
- The F1 identity-policy half is established by static tracing plus the
  differing policy constants. An end-to-end real-artifact reproduction through
  `/candidates` was not run.
- No browser or Playwright verification was performed. The Studio V2 rendering claim
  is based only on the API calls in `frontend-research-v2/src/api/client.ts`.
- No broad or baseline verification was run, as instructed.
- `README.md` and `MISSION.md` were not re-read in detail.
  `analysis-reports/research-workflow-audit.md` was used only as historical context.

## 9. Recommended next actions (by importance)

1. **Fix F1.** Define and document (ADR) the cross-ticket development-identity
   contract between Ticket 16's strict snapshot and Ticket 17's resampled analysis
   series. Read the proposed symbol's contract from `data_window_contracts`. Add the
   unmocked real-artifact `/candidates` integration test. Until then, report
   `NO_ELIGIBLE_CANDIDATE` as "binding unsatisfiable", not as an evidence outcome.
2. **Fix F2.** Make deterministic panel failures terminal `FAILED`, bound resumable
   retries, and re-dispatch `RESUMABLE` jobs on resubmission. Add the regression tests
   in §5.
3. **Fix F3.** Apply the Ticket 49 sub-daily-gap policy to an aligned final day, or
   disclose the dropped bucket to the calendar gate.
4. Decide the fate of the legacy `/api/research/candidate-selection` route
   (deprecate, or relabel as non-authoritative) before any Ticket 20 freeze route is
   wired.
5. Compare snapshot partition identities with admitted partition identities before
   sealing (unresolved question 2). Advance Ticket 114 before any holdout evaluation.
