# REGIMEGRID-16 — Backend evidence and replay result contract

## Status

`resolved`

## Blocked by

`11-typed-configuration-contract.md`, `15-guarded-epoch-transition.md`

## Can run in parallel with

`17` may begin on mocked typed fixtures only; it cannot claim completion until this ticket is complete.

## Objective

Expose authoritative, backend-owned configuration, classifier, gate, epoch, inventory, and economic evidence.

## Required evidence

- Submitted and effective configuration.
- Dataset identity and verified range.
- Warm-up and indicator parameters.
- State timeline or transition-adjacent snapshots.
- Candidate/active state.
- Persistence and gate outcomes.
- Transition request, acceptance, rejection, and failure reasons.
- Old/new epoch identity.
- Canceled orders and late fills.
- Inventory and permission effects.
- Fees, drawdown, return, and cycle-margin warnings.

## Acceptance criteria

- Evidence is generated from real execution inputs.
- Proposed transitions are distinguishable from activated transitions.
- Missing sections are explicitly marked unavailable/uncomputed.
- Frontend types are generated or kept contract-synchronized.
- Preview and replay use the same backend semantics.

## Required tests

- Result schema contract tests.
- Evidence provenance tests.
- Real route-level execution test.
- Preview/replay parity test.

## Done when

The result payload contains enough information for a reviewer to explain every material adaptive decision without inspecting internal logs.

## Answer

Implemented as a new, additive durable Grid Lab run boundary that reuses the existing
`SqliteStudioRunStore`/Experiments-job route pattern — no second dataset, download, or job
store was created.

**Backend (new files/additions):**
- `gridlab-studio/backend/gridlab_runs.py` (new) — resolves the ticket-10/11 dataset
  selection, builds the effective `GridConfig` via `gridlab.api.facade._build_config`/
  `_build_strategy` (the same private helpers `run_backtest()` itself uses — reused, not
  reimplemented), runs a REAL `BacktestEngine(config).run(data, strategy)`, computes
  metrics/benchmarks via the existing `gridlab.results` functions, and maps
  `strategy.epochs` (ticket 15's live evidence) 1:1 into a new `GridLabEpochEvidence`
  Pydantic model — every field name matches the engine's actual dict keys
  (`status`, `decision_outcome`, `confirmed_state`, `late_fill_order_ids`,
  `activated_epoch_index`, `failure_reason`, etc.), nothing invented.
- `gridlab-studio/backend/schemas.py` — additive `GridLabRunRequest`,
  `GridLabEvidenceProvenance`, `GridLabRunConfigurationEvidence`,
  `GridLabRunDatasetEvidence`, `GridLabRunEngineEvidence`, `GridLabGateEvidence`,
  `GridLabEpochEvidence`, `GridLabRunEvidence`, `GridLabRunJob*`. Existing
  `StudioBacktestResult`/`StudioBacktestRun`/`ProductionDatasetProvenance` (Experiments'
  contract) untouched.
- `gridlab-studio/backend/studio_runs.py` — additive `save_gridlab_run_job` /
  `get_gridlab_run_job` / `list_gridlab_run_jobs` / `latest_gridlab_run_job_by_cache_key`
  on the *same* `SqliteStudioRunStore` class used by Experiments — same SQLite database,
  same durability guarantees, no parallel store.
- `gridlab-studio/backend/app.py` — new `/api/studio/gridlab/runs` (POST, 202 + background
  thread), `GET /api/studio/gridlab/runs`, `GET /api/studio/gridlab/runs/{id}`,
  `POST /api/studio/gridlab/runs/{id}/cancel` — mirrors the Experiments-job route exactly
  (QUEUED → RUNNING → COMPLETED/FAILED/RESUMABLE, cache-key dedupe/resume via
  `_JOB_RESUME_ELIGIBLE_STATUSES["gridlab_runs"]`).
- `provenance.computed`/`unverified_sections` reuses the exact dict-shape convention from
  `gridlab/src/gridlab/research/panel_robustness.py` (ticket 17's pattern): when a run
  produces zero regime-transition records (e.g. a very short window with no state
  changes), `computed=False` and `unverified_sections=["transition_evidence"]` — proven by
  a dedicated short-window test rather than asserted by inspection.

**Frontend (bounded, ticket-12's shell extended minimally):**
- `GridLabPanel.tsx` — added a "Run backtest" button (in addition to ticket-12's existing
  "Preview submission payload" button), which POSTs the same
  `buildGridLabSubmissionPayload()` shape to the new route, polls to completion, and
  renders the raw returned evidence JSON. No charts, comparisons, or analysis were added —
  that remains REGIMEGRID-17's scope.
- Corrected a transparency defect I found in review: `App.tsx`'s Grid Lab nav copy
  (inherited from ticket 12, when only a payload preview existed) still read "the browser
  previews the payload and never executes a run" / authority "PREVIEW ONLY" after this
  ticket added real execution. Had the implementing agent fix this to accurately state
  that "Run backtest" submits a real backend-executed historical replay job returning
  backend-owned evidence (still just a backtest — no Paper/Testnet/live authority implied
  or added). Verified the corrected copy directly; confirmed no other files were touched
  by that follow-up.
- `openapi.json`/`schema.d.ts` regenerated.

**Independent verification (performed by me, not just agent self-report):**
- `pytest gridlab-studio/tests/test_ticket16_gridlab_evidence.py -v` → 4/4 passed (I ran
  this myself). Reviewed all 4 tests in full: they resolve a real ticket-10/11 dataset
  selection against the production archive fixture, run the real engine via
  `compute_gridlab_run_evidence`/`_run_engine` (no mocks), and independently recompute
  expected epoch/metrics/effective-config values to assert route output isn't canned —
  not shape-only tests.
- `pytest gridlab-studio/tests/ -k "ticket10 or ticket11 or ticket16 or ticket40 or ticket41 or experiments" -q` →
  29/29 passed (I ran this myself).
- Full suite `pytest gridlab/tests/ gridlab-studio/tests/ -q` → exit code 0, no failures (I
  ran this myself in the background and confirmed via exit code, per this repo's known
  log-truncation quirk on long-running redirected runs).
- `pnpm run typecheck` → clean (I ran this myself independently after the agent's fix).
- Reviewed `gridlab_runs.py`, the new `schemas.py` classes, and the `app.py` route wiring
  line-by-line myself; confirmed `gridlab/src/gridlab/strategy/grid.py` and
  `gridlab/src/gridlab/engine/engine.py` diffs are byte-identical to what ticket 15 already
  established (same 4-line engine hook, same ~445-line grid.py diff) — this ticket did not
  touch the live engine or epoch-record shape, only consumed it.
- Reviewed `git status --short` — no unrelated Experiments schema changes, no ticket-17
  scope (no charts/analysis/comparison code), no stray documentation/learning artifacts.

**Minor non-blocking note:** `gridlab_runs.py` calls `gridlab.api.facade._build_config`/
`_build_strategy` — private (underscore-prefixed) helpers rather than a public facade
function — because the public `run_backtest()` wrapper doesn't expose the built
`GridStrategy` instance needed to read `strategy.epochs`. This is a reasonable, minimal
reuse of existing logic rather than reimplementing config/strategy construction, but a
future ticket could promote a public accessor if this pattern is needed elsewhere.

**Existing Experiments impact:** none — verified by the regression subset and full suite,
and by diff review confirming no Experiments schema/route/component was touched.

**Existing ticket-15/legacy-adaptive impact:** none — `grid.py`/`engine.py` diffs unchanged
from ticket 15's already-verified state.
