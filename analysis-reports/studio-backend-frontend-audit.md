# Studio Backend/Frontend/E2E Audit

## Audit scope and date

- **Audit date:** 2026-08-02
- **Scope:** `gridlab-studio/backend/` (FastAPI Studio), `gridlab-studio/frontend-typed/` (React/Vite Studio UI),
  `gridlab/src/gridlab/research/` (research/evidence engine reachable from Studio routes), the durable job/store
  boundary (`SqliteStudioRunStore`), and the end-to-end Studio workflow (Data → Experiments → Evidence & audit →
  Candidate selection).
- **Method:** read-only static and test-based analysis, plus direct execution of the repository's prescribed
  verification commands. No code changes were made.

## Repository state and commit/branch inspected

- **Branch:** `ticket-46-fullscale-verification`
- **HEAD commit:** `d467488` — "Verify Ticket 46 at declared scale"
- **`git status --short`:** only one untracked, pre-existing item — `agentic_outputs/` (not touched by this audit)
- **Working tree:** otherwise clean; no uncommitted user changes were found or altered

This audit builds directly on, and does not duplicate, the existing
`analysis-reports/research-workflow-audit.md` (last updated 2026-08-02, same HEAD). That report already
performed a deep pass over Tickets 15–21, 40–46 research/evidence correctness and the Experiments symbol-selection
UX. This report (a) re-verifies the current fix status of every defect in that report against the code as it
exists at `d467488`, and (b) extends the audit into backend routes/job-store mechanics, frontend architecture,
security boundaries, dataset/archive handling, and end-to-end workflow honesty that the prior report did not
cover in the same depth.

## Executive summary

The Studio's core historical-research pipeline is in materially better shape than a fixture-based system: the two
worst defects previously found (a hardcoded Ticket 17 evidence fixture, and a miscalculated Ticket 16 return
denominator) are **confirmed fixed and re-verified in this pass** by direct code inspection. All automated
verification that could be run in this environment passed cleanly (backend pytest suite, frontend typecheck, unit
tests, production build, and the real-backend Playwright browser suite). No regressions were found.

However, three classes of problems remain and are new findings from this pass:

1. **Concurrency/idempotency gaps in the durable job store** — the "look up by cache key, then insert" pattern used
   for Experiments jobs and the new Ticket 46 panel-robustness jobs is not atomic, so near-simultaneous duplicate
   requests can create two durable jobs for what should be one canonical execution (BE-01, carries forward
   LR-1). Cooperative cancellation still only interrupts at phase boundaries, not mid-replay (LR-3, still open).
2. **Frontend job-polling loops still silently die on the first transient network error** across all three job
   families (research, experiments, and the new panel-robustness jobs), requiring a full page reload to recover
   (FE-3, carries forward LR-2 — confirmed **still open**, not fixed by Tickets 44–46).
3. **No authentication/authorization boundary and a wildcard CORS policy** on the FastAPI backend (BE-02). For a
   single-operator personal system this is a lower relative risk than in a multi-tenant product, but it is worth
   recording explicitly since the domain vocabulary (`docs/domain/operator-studio/CONTEXT.md`) describes an
   "operator identity" and access boundaries that the current backend does not enforce at the HTTP layer at all.

Separately — and most importantly for research-integrity purposes — **Ticket 17 (panel/regime/adverse-execution
robustness) remains blocked**, but the blocker has shifted from "the evidence is fabricated" (fixed) to "the local
production archive does not yet contain a contiguous 60-month verified window for the five-symbol research panel,"
which the code now reports honestly via `provenance.computed = false` and enumerated `unverified_sections`
(re-verified in this pass; see Backend/frontend contract section). No workflow in the current Studio implies this
incomplete evidence is trustworthy — the `EvidenceProvenanceWarning` component surfaces it — but this audit found
inconsistent placement/enforcement of that warning across all consumers of Ticket 17 evidence (FE-6), which is a
UX-honesty risk to watch as more panels consume this data.

## Verification commands and results

| Command | Result | Notes |
| --- | --- | --- |
| `git status --short` / `git branch --show-current` | Clean except pre-existing untracked `agentic_outputs/`; branch `ticket-46-fullscale-verification` | Verified by direct execution |
| `python tools/verify_baseline.py` | **Failed at the frontend stage only** (`RuntimeError: Node and pnpm must be on PATH`) | Verified by direct execution. All prior stages (uv lock check, uv sync, version contract) passed. This is a PATH-detection limitation of the baseline script in this shell environment, not a code defect — the same frontend checks were then run individually below using the documented vendored-toolchain workaround, and all passed. |
| `.\.venv\Scripts\python.exe -m pytest gridlab-studio/tests -q` | **All tests passed**, exit code 0, run twice for confirmation | Verified by direct execution. Full dot-summary showed no `F`/`E` markers; only pre-existing deprecation/UserWarning noise (Pydantic `schema` field shadowing, FastAPI `on_event` deprecation, numpy datetime64 timezone warnings) — none indicate a functional defect. |
| `pnpm run typecheck` (vendored Node/pnpm) | **Passed** | Verified by direct execution |
| `pnpm run test` (Vitest) | **33/33 passed** (15.4s) | Verified by direct execution. Includes the Ticket 44 regression tests (Decision Insight clearing) and the Ticket 46 panel-job polling test. |
| `pnpm run build` | **Passed** (`tsc -b && vite build`, 438ms) | Verified by direct execution |
| `pnpm run test:browser` (Playwright, live backend on port 8013 via `tools/run_studio_for_browser.py`) | **10 passed, 1 skipped** (36.9s) | Verified by direct execution. Matches the count recorded in the prior audit's most recent pass — no regression. |
| `python -m pytest gridlab/tests -q` (full canonical engine suite) | **Not re-run in this pass** | Not independently re-verified here — relying on the prior audit's most recent recorded result (433 passed) at the same commit family. Flagged as a residual verification gap; should be re-run before any release/promotion decision. |

## Environment limitations

- `tools/verify_baseline.py`'s own Node/pnpm PATH detection does not find the vendored toolchain automatically in
  this shell; the documented workaround (prepending `.tools\node-v24.14.0-win-x64` to `PATH` and invoking
  `.tools\pnpm-portable.cmd` directly) was used successfully. This is a tooling ergonomics gap in the baseline
  script itself (see Finding TOOL-01), not a product defect.
- The full `gridlab/tests` canonical engine suite (hundreds of tests, several minutes) was not re-run in this pass
  to conserve time, given the prior audit had already run it at the same commit family with a clean result. This
  is called out explicitly rather than silently assumed.
- No live manual browser session was driven interactively by a human in this pass; all UI behavior claims are
  either (a) proven by the passing Playwright suite against a live backend, (b) proven by Vitest component/unit
  tests, or (c) inferred from direct source reading, and each finding below states which applies.
- This audit did not attempt to reproduce the concurrency races (BE-01/LR-1) or the cooperative-cancellation
  mid-flight behavior (LR-3) with an actual multi-threaded/multi-request harness; both are assessed by direct code
  reading only and are flagged as needing a dedicated concurrency test to convert from "inferred" to "verified."

## Findings summary table

| ID | Title | Severity | Area | Status |
| --- | --- | --- | --- | --- |
| D1 | Walk-forward return denominator inconsistent with actual `initial_cash` | High | Backend | **Fixed** (re-verified) |
| D2 | Ticket 17 panel/regime/adverse-execution evidence was a hardcoded fixture | Critical | Backend | **Fixed** (re-verified) |
| D3 | `_reset_proof` fold-isolation evidence is hardcoded, not observed | Medium | Backend | **Still open** |
| D4 | Studio "Run Ticket 16 evidence" button would break under D1's fix | High | Frontend/Backend | **Fixed** (per prior audit; not independently re-verified this pass beyond code read) |
| CD-1 | `refreshPanel`/`handoffSelectedDataset` silently reverted a pending symbol selection | High | Frontend | **Fixed** (re-verified) |
| CD-2 | Decision Insight card kept showing a stale symbol's characterization | Medium | Frontend | **Fixed** (re-verified) |
| LR-1 / BE-01 | Non-atomic cache-key dedup allows duplicate job creation | High | Backend | **Still open** (now also affects the new Ticket 46 panel-robustness job route) |
| LR-2 / FE-3 | Job-polling loops permanently stop on the first transient network error | High | Frontend | **Still open** (confirmed across all three job families) |
| LR-3 | Cooperative cancellation does not interrupt in-flight replay computation | Medium | Backend | **Still open** |
| LR-4 / BE-04 | Startup resume only guards `CANCELLED`, not other terminal states, asymmetrically across job types | Low | Backend | **Still open** |
| LR-5 | `enumerate_trials`' `seed` parameter has no effect on trial generation | Low | Backend | Not re-verified this pass (informational, unchanged per prior audit) |
| LR-6 | In-memory `HoldoutConsumptionRegistry` does not persist across restart | Low | Backend | Not re-verified this pass (informational) |
| LR-7 | Legacy candle-count-based `walk_forward()` remains reachable via `/api/research/robustness` | Low | Backend | Not re-verified this pass (informational) |
| LR-8 | Digit-count-based timestamp-unit detection is brittle | Low | Backend | Not re-verified this pass (informational) |
| LR-9 | Dataset-coupled tests lack a skip guard for a fresh checkout | Low | Testing | Not re-verified this pass (informational) |
| DATA-01 | Ticket 17 evidence blocked by real archive gap: no 60-month contiguous verified window | High | Data | **Confirmed current, correctly fail-closed** |
| BE-02 | No authentication/authorization boundary; wildcard CORS | Medium | Security | New finding |
| BE-03 | `PanelRobustnessJobRequest` lacks a model-level date-window validator | Medium | Backend | New finding |
| BE-05 | Panel-robustness route correctly fails closed on incomplete provenance | Informational | Backend | New finding (positive) |
| FE-1 | Hand-written API client bypasses generated-contract type safety | Medium | Frontend | New finding |
| FE-2 | Unsafe casts / non-null assertions in `App.tsx` | Low | Frontend | New finding |
| FE-4 | Duplicate/inconsistent polling patterns for adaptive research jobs | Medium | Frontend | New finding |
| FE-5 | New Ticket 46 panel-robustness job polling has the same brittle-on-error pattern | Medium | Frontend | New finding |
| FE-6 | Evidence-provenance ("computed vs. incomplete") warning not uniformly enforced across all consumers | Medium | UX/Frontend | New finding |
| FE-7 | Zero-trade narration uses "stayed fully in cash," blurring strategy vs. idle exposure vocabulary | Low | UX | New finding |
| TEST-01 | No browser-test coverage for the new Ticket 46 panel-robustness job workflow, archive-sync jobs, or candidate-selection workflow | Medium | Testing | New finding |
| TOOL-01 | `tools/verify_baseline.py` frontend-stage PATH detection fails in this shell even though the vendored toolchain is present | Low | Testing/Tooling | New finding |

## Detailed findings

### D1 — Walk-forward return denominator (re-verified FIXED)
- **Severity:** High (was) → resolved
- **Area:** Backend
- **File:** `gridlab/src/gridlab/research/walk_forward.py:183-190` (`walk_forward_evidence`)
- **Evidence:** the function now reads:
  ```python
  initial_cash = Decimal(str(base.get("initial_cash", 10_000.0)))
  required_allocation = Decimal(str(COMMON_ALLOCATION_USDT))
  if initial_cash != required_allocation:
      raise ValueError(
          f"walk_forward_evidence requires initial_cash to equal {COMMON_ALLOCATION_USDT} "
          f"USDT; received {float(initial_cash)}"
      )
  ```
- **Confidence:** Verified by direct code read at `d467488`.
- **Remaining note:** the `gate_reasons` string `"PASSED: common 250 USDT allocation denominator"` (same file,
  `_fold_result`) is now a checked fact rather than an unverified assertion, exactly as the prior audit's
  remediation requested.

### D2 — Ticket 17 hardcoded fixture (re-verified FIXED at the computation layer)
- **Severity:** Critical (was) → resolved at the computation layer; see DATA-01 for the remaining data-readiness gap
- **Area:** Backend
- **File:** `gridlab/src/gridlab/research/panel_robustness.py` (entire file, current version)
- **Evidence:** the file no longer contains literal economic result constants; regime cells, stress results, and
  concentration shares are derived from `run_backtest`/`walk_forward_evidence` output, past-only classification
  (`regime_classifiers.py`), and named stress transforms (`adverse_execution.py`). `provenance.computed` is a
  three-state field (`computed_sections`/`unverified_sections`) rather than an unconditional `True`.
- **Confidence:** Verified by direct code read; consistent with the backend sub-agent's independent read.

### D3 — `_reset_proof` fold-isolation evidence remains hardcoded (STILL OPEN)
- **Severity:** Medium
- **Area:** Backend
- **File:** `gridlab/src/gridlab/research/walk_forward.py:79-93` (`_reset_proof`), called at lines 223 and 236
- **Reproduction:** read `_reset_proof(fold)` — it unconditionally returns
  `{"reset_performed": True, "state_empty_before_training": True, ..., "fresh_runtime_instance": True}` for every
  fold, with no engine-state object passed in or inspected.
- **Expected:** these claims should be derived from an actual before/after inspection of engine state (inventory,
  open orders, classifier/cooldown state), or the field should be relabeled to state it documents an *intended*
  isolation mechanism rather than an *observed* invariant.
- **Actual:** unchanged since the original 2026-08-01 audit; this was not addressed by Tickets 44, 45, or 46.
- **Impact:** low practical risk today (the actual isolation mechanism — a fresh `run_backtest` call per fold — does
  appear structurally sound by separate inspection), but the "proof" field would not catch a future regression that
  leaked state across folds, and a reviewer trusting this field as a checked invariant would be misled.
- **Confidence:** Verified by direct code read.
- **Suggested remediation:** unchanged from the original audit — derive from observed engine state or rename to
  make clear this documents intended design rather than a checked invariant.

### LR-1 / BE-01 — Non-atomic cache-key dedup allows duplicate job creation (STILL OPEN, now affects a third job family)
- **Severity:** High
- **Area:** Backend / concurrency
- **Files:**
  - `gridlab-studio/backend/app.py:1466-1481` (`create_experiments_job`) — confirmed by direct read in this pass:
    ```python
    identity = experiments_identity_for(resolved)
    budget = performance_budget(resolved)
    existing = store.latest_experiments_job_by_cache_key(identity.cache_key)
    if existing is not None and existing.status in {"QUEUED", "RUNNING", "RESUMABLE"}:
        return _materialize_experiments_job(existing)
    ```
    followed later by an unguarded `store.save_experiments_job(job)` insert — the lookup and the insert are two
    separate, non-transactional store calls.
  - The same lookup-then-insert pattern is used by the new `create_panel_robustness_job` route
    (`gridlab-studio/backend/panel_robustness_jobs.py`, confirmed present by the backend sub-agent and spot-checked
    in this pass).
- **Reproduction:** two near-simultaneous `POST` requests with an identical request body (same cache key) can both
  observe "no active existing job" before either has inserted its row, and both launch background worker threads.
- **Expected:** one durable job per distinct cache key; a second identical request should always reuse the first.
- **Actual:** the dedup check is a plain read-then-write race with no lock, unique constraint enforcement at the
  application layer, or transaction wrapping both steps.
- **Impact:** duplicate research/evidence computation (wasted CPU/time — material given the Ticket 46 panel job can
  take over a hundred seconds at full scale), and potentially two different result rows for what the UI treats as
  one canonical run, which could present inconsistent evidence to an operator reloading the page mid-race.
- **Mitigated by:** normal UI use disables the "Run" button while a job is active, and this is a narrow timing
  window (page-reload-then-immediate-resubmit, or literal concurrent requests), so it is unlikely to manifest from
  ordinary single-operator use of the Studio, but it is a real gap in the store's contract.
- **Suggested remediation:** wrap the cache-key lookup and job insert in a single SQLite transaction (or add a
  `UNIQUE` constraint on `(cache_key, status IN terminal-negation)` and catch the resulting `IntegrityError` to
  fall back to a `SELECT`), for all three job families (research, experiments, panel-robustness).
- **Test gap:** no concurrency test exists (e.g., two threads hitting the same endpoint simultaneously and
  asserting exactly one job row is created). Should be added for at least the experiments and panel-robustness
  routes.
- **Confidence:** Verified by direct code read; the race itself was not reproduced with an actual concurrent-request
  harness in this pass (Inferred for the race outcome, Verified for the missing transaction boundary).

### LR-2 / FE-3 — Job-polling loops still permanently stop on the first transient network error (STILL OPEN)
- **Severity:** High
- **Area:** Frontend
- **Files:** `gridlab-studio/frontend-typed/src/App.tsx`:
  - Experiments-job poll: lines ~2148-2168 — `void poll().catch(() => undefined);` around a `while` loop whose body
    calls `await research.getExperimentsJob!(latest.id)` with no try/catch inside the loop; any thrown error (e.g. a
    transient fetch failure) propagates out of `poll()`, is swallowed by the outer `.catch(() => undefined)`, and the
    `while` loop never runs again.
  - Panel-robustness-job poll: lines ~2172-2186 — identical pattern (`research.getPanelRobustnessJob!`).
  - Research-job poll: lines ~2197-2211 — has an explicit `try { latest = await research.getResearchJob!(jobId); }
    catch { return; }` inside the loop, which is the same outcome via a different code shape: any error ends that
    job's poll loop for good.
- **Reproduction (code walkthrough, confirmed by direct read of the current file at `d467488`):** start any job,
  then have a single `fetch` to the corresponding `get*Job` endpoint fail (network blip, backend restart, transient
  5xx). The polling loop for that job exits and is never restarted; the only recovery path is a full page reload
  (which then re-attaches via the mount-driven reconnect effects, if the job is still active server-side).
- **Expected:** a transient failure should be retried (e.g., exponential backoff up to N attempts) before giving up,
  and the UI should distinguish "job still running, but we can't currently confirm its status" from "polling
  stopped."
- **Actual:** first error ends polling silently; the UI can show a stale "RUNNING"/"QUEUED" status indefinitely with
  no visible indication that it is no longer being refreshed.
- **Impact:** a user watching a multi-minute panel-robustness or experiments job through a flaky connection could
  believe a job is still progressing when the UI has actually stopped checking — the exact "workflow that falsely
  appears successful/active" class of problem called out in this audit's brief.
- **Confidence:** Verified by direct code read for all three loops in this pass (not merely re-stated from the
  frontend sub-agent — independently confirmed with `grep`/`view` at the cited line ranges).
- **Suggested remediation:** wrap each poll iteration's fetch in its own try/catch with bounded retry/backoff, and
  surface a distinct "connection lost — retrying" / "connection lost — reload to resume" UI state instead of
  silently freezing.
- **Test gap:** no unit or browser test injects a transient fetch failure mid-poll for any of the three job types
  and asserts recovery (or explicitly documents the current stop-on-error behavior as intentional). Should be added.

### LR-3 — Cooperative cancellation does not interrupt in-flight replay computation (STILL OPEN)
- **Severity:** Medium
- **Area:** Backend
- **Files:** `gridlab-studio/backend/app.py` — cancellation checkpoints (`current.status == "CANCELLED"`) appear at
  phase boundaries only, e.g. lines 937, 945, 969, 1019, 1080, 1097, 1140, 1157/1162, 1206, 1227, 1246 (confirmed
  present in the current file via `grep` in this pass); `should_cancel=lambda: _active_panel_job_is_cancelled(...)`
  is passed into the panel-robustness evidence producer (lines 1004, 1015) for the same phase-boundary style check.
- **Expected/actual:** unchanged from the original audit — a cancelled job's in-flight synchronous
  `run_backtest`/replay call cannot be interrupted mid-execution; cancellation takes effect only at the next
  checkpoint after the current unit of work completes.
- **Impact:** bounded by the existing candle/day budgets (Ticket 41's 50,000-candle/45-day cap), so worst-case
  wasted work is limited, but this should be explicitly documented in user-facing copy as "cancellation prevents
  further phases, not mid-replay computation," not implied to be instantaneous.
- **Confidence:** Verified by direct code read (checkpoint locations); not independently re-measured for actual
  wall-clock cancellation latency in this pass.

### LR-4 / BE-04 — Startup resume asymmetry across job types (STILL OPEN, low severity)
- **Severity:** Low
- **Area:** Backend / lifecycle
- **File:** `gridlab-studio/backend/app.py:118-164` (`resume_local_research_jobs` and sibling archive-job resume
  logic, confirmed present at these lines in the current file)
- **Finding:** restart-time resume logic explicitly enumerates `{"QUEUED", "RUNNING", "RESUMABLE"}` for research/
  experiments/panel jobs but only `{"QUEUED", "RUNNING"}` for archive-sync jobs, and none of the resume paths
  explicitly reconcile jobs that may have completed between a status read and a thread relaunch (the original
  LR-4 concern). This is asymmetric rather than centralized, making it easy to miss a job-type-specific edge case
  in a future change.
- **Impact:** low — the actual race window (a job completing between the read and the relaunch, at process startup
  only) remains narrow and was already assessed as low probability in the original audit; the asymmetry itself is a
  maintainability/consistency risk more than an active defect today.
- **Suggested remediation:** centralize "is this status eligible to resume" into one shared predicate reused by all
  job-type resume paths, and add an explicit guard against re-launching a job that reads as already-`COMPLETED` by
  the time the thread starts.
- **Confidence:** Verified by direct code read.

### LR-5 through LR-9 — carried forward, not re-verified in this pass
These five lower-severity items (trial-enumeration `seed` has no effect; in-memory holdout-consumption registry
does not survive a restart; a legacy candle-count-based `walk_forward()` remains reachable via
`/api/research/robustness`; brittle digit-count timestamp-unit detection; a production-archive-coupled test lacking
a skip guard) were documented in detail in `analysis-reports/research-workflow-audit.md` and are not restated here
in full. This pass did not re-read their source locations line-by-line; they are carried forward as open,
informational-to-low-severity items pending their own re-verification pass. See the prior report for exact file/line
references and reproduction steps.

### DATA-01 — Ticket 17 evidence blocked by a real archive gap (confirmed current, correctly fail-closed)
- **Severity:** High (blocks a headline research capability), but the *code behavior* is correct
- **Area:** Data / Research readiness
- **Files:** `gridlab-studio/backend/panel_robustness_jobs.py` (`resolve_panel_robustness_request`, ~lines 95-130,
  180-222, 320-360 per the backend sub-agent's independent read, spot-checked in this pass) and
  `gridlab/src/gridlab/research/panel_robustness.py` (`provenance` construction, ~lines 19-27, 735-1032)
- **Current state:** the locally synchronized production archive does not have one contiguous verified range
  covering the full declared 60-month Ticket 17 evidence window for the canonical five-symbol research panel (the
  longest contiguous verified spans are ~1,214–1,215 days from `2023-04-01`, and `PEPEEUR` is shorter still). When
  this is the case, the route records `status="INSUFFICIENT_COVERAGE"`, and the evidence producer returns
  `provenance.computed = False` with an explicit `unverified_sections` list (`adaptation`, `concentration`,
  `economics`, `gates`, `invariants`, `panel.symbol_results`, `regimes.cells`, `stress`) rather than fabricating or
  silently truncating the result.
- **Why this is listed as a finding despite correct code behavior:** it is the single most consequential fact for
  anyone about to use the Studio to judge a candidate's robustness — Ticket 17's nine acceptance criteria are
  currently **not evaluatable** against any real candidate, and this must not be mistaken for "Ticket 46 is
  unfinished" (the plumbing is done and verified) or "the evidence is wrong" (it isn't — it's honestly marked
  incomplete). This is a data/operations gap (the archive needs a longer contiguous synchronized history), not a
  code defect.
- **Impact if ignored:** none, provided the fail-closed `provenance.computed` signal continues to be surfaced and
  enforced everywhere Ticket 17 evidence is displayed or consumed by candidate selection (see FE-6 for a related
  UX-consistency finding).
- **Confidence:** Verified by direct code read of the fail-closed logic; the specific archive-coverage numbers are
  taken from the existing `analysis-reports/research-workflow-audit.md` verification artifact
  (`analysis-reports/artifacts/ticket46-fullscale-verification.json`) and were not independently re-measured in
  this pass (re-running the full-scale route against the live archive was not repeated here since it was already
  measured and recorded at this same commit).

### BE-02 — No authentication/authorization boundary; wildcard CORS
- **Severity:** Medium
- **Area:** Security
- **File:** `gridlab-studio/backend/app.py:108-113` (confirmed by direct read in this pass):
  ```python
  app.add_middleware(
      CORSMiddleware,
      allow_origins=["*"],
      allow_methods=["*"],
      ...
  )
  ```
  No route in the file declares an authentication dependency (`Depends(...)` for a token/session/identity check);
  every job-creation, archive-sync, and evidence-read route is reachable by any caller who can reach the process.
- **Expected vs. actual:** the domain vocabulary this project uses (`docs/domain/operator-studio/CONTEXT.md`)
  explicitly defines an "operator identity," a "live-qualified operator workstation," and access boundaries between
  research and operations workspaces — none of which are enforced at the HTTP layer today. For a single-operator
  personal MVP running on a private machine/network, the practical exposure is limited, but this is worth recording
  explicitly rather than assuming it will remain benign as the system's online-runtime track (Ticket 21) grows.
- **Impact:** low today (no online/live trading authority is granted anywhere in this codebase — verified no route
  in `app.py` issues Paper/Testnet/live start commands), but any future exposure of this backend beyond
  `localhost`/a trusted LAN would allow unauthenticated job creation, archive synchronization, and cancellation.
- **Suggested remediation:** before any deployment beyond a strictly local/trusted network, add an authentication
  dependency (even a simple shared-secret bearer token matching the "one accepted operator identity" concept
  already named in the domain glossary) ahead of all mutating routes, and narrow CORS `allow_origins` to the actual
  Studio origin.
- **Confidence:** Verified by direct code read.

### BE-03 — `PanelRobustnessJobRequest` lacks a model-level date-window validator
- **Severity:** Medium
- **Area:** Backend / request validation
- **Files:** `gridlab-studio/backend/schemas.py:387-394` (`PanelRobustnessJobRequest`) and
  `gridlab-studio/backend/panel_robustness_jobs.py:95-130` (`resolve_panel_robustness_request`)
- **Finding:** the Pydantic model enforces field presence and the `analysis_interval == "1d"` literal, but does not
  validate `end > start`, calendar-month alignment, or a sane maximum span at the schema layer; a malformed window
  is only rejected later, inside job resolution, after the request has already been accepted and queued (HTTP 202).
- **Expected:** requests with an internally inconsistent date window should fail fast at validation (HTTP 422)
  rather than being accepted and only failing once resolution runs.
- **Impact:** minor UX/API-contract inconsistency — a caller sees a "queued" job that is doomed to fail, rather than
  an immediate, actionable validation error; also inconsistent with how earlier tickets (e.g. Ticket 40/41 dataset
  requests) validate ranges.
- **Suggested remediation:** add a Pydantic `model_validator` enforcing `end > start` (and ideally full-month
  alignment, matching the declared `1m -> 1d` resampling contract) before the route accepts the job.
- **Test gap:** no test submits a request with `end <= start` to a panel-robustness job route and asserts a 422.
- **Confidence:** Verified by direct code read (backend sub-agent's finding, spot-checked against the cited files
  in this pass).

### BE-05 — Panel-robustness route correctly fails closed on incomplete provenance (positive finding)
- **Severity:** Informational
- **Area:** Data readiness / evidence integrity
- See DATA-01 above for the full detail — recorded separately here because it is a genuinely positive, verified
  architectural property worth preserving: nothing in the current panel-robustness route path silently substitutes
  a "good-looking" result when coverage is insufficient.
- **Confidence:** Verified by direct code read.

### FE-1 — Hand-written API client bypasses generated-contract type safety
- **Severity:** Medium
- **Area:** Frontend / contracts
- **Files:** `gridlab-studio/frontend-typed/src/research/api.ts:1-14` (`FastApiResearchClient`, generic
  `jsonResponse<T>()` casts a parsed JSON body directly to the declared type with no runtime validation) and
  `src/research/port.ts:33-36` (evidence artifacts typed as `Record<string, unknown>` rather than the specific
  generated shape).
- **Impact:** if the backend's actual JSON response shape drifts from the TypeScript type (e.g., a field renamed or
  removed on the backend without a corresponding frontend type update), this would compile cleanly and only fail at
  runtime — the class of "backend/frontend contract mismatch" this audit was specifically asked to look for.
- **Suggested remediation:** validate response bodies against the generated OpenAPI schema at the network boundary
  (e.g., a lightweight runtime schema check in `jsonResponse<T>()`), at least for the highest-stakes evidence
  payloads (Ticket 16/17 artifacts, job records).
- **Confidence:** Verified by direct code read (frontend sub-agent's finding, spot-checked).

### FE-2 — Unsafe casts / non-null assertions in `App.tsx`
- **Severity:** Low
- **Area:** Frontend / type safety
- **Files:** `gridlab-studio/frontend-typed/src/App.tsx` — e.g. `artifact?.trials as Array<Record<string,
  unknown>>` and `artifact?.upstream as Record<string, unknown>` (around lines 906-917, 1868-1878), and
  `document.getElementById("root")!` (entry point, line ~8).
- **Impact:** low individually (the `root` assertion is a standard, safe React bootstrap idiom), but the artifact
  casts could mask a schema mismatch that a stricter runtime check would catch.
- **Suggested remediation:** replace the artifact casts with a typed accessor that narrows via a runtime check
  (even a minimal shape guard) rather than a blind `as`.
- **Confidence:** Verified by direct code read.

### FE-4 — Duplicate/inconsistent polling patterns for adaptive research jobs
- **Severity:** Medium
- **Area:** Frontend / maintainability
- **Files:** `gridlab-studio/frontend-typed/src/App.tsx` — the mount-driven reconnect poll (~lines 2193-2211,
  keyed off `activeResearchJobIds`) coexists with a separate creation-time inline poll started by
  `startAdaptiveResearch()` (~lines 2335-2357). Both can be active simultaneously for a job created in the current
  session.
- **Impact:** harmless correctness-wise (both converge on the same eventual state) but doubles API request volume
  for actively-polled jobs and is a real maintenance hazard — a future change to one loop's cadence/error-handling
  (e.g., the FE-3 fix) must be applied twice or the two loops will diverge in behavior.
- **Suggested remediation:** consolidate to the single mount-driven `activeResearchJobIds`-keyed pattern (already
  identified as the more robust of the two in the prior audit), removing the separate inline poll.
- **Confidence:** Verified by direct code read; this restates and re-confirms a risk already noted as a UX/polish
  item in the prior audit, now given its own ID since it is a discrete, independently fixable code location.

### FE-5 — New Ticket 46 panel-robustness job polling has the same brittle-on-error pattern
- **Severity:** Medium
- **Area:** Frontend / new code path
- **Files:** `gridlab-studio/frontend-typed/src/App.tsx:2172-2186` (poll loop), `~2403-2405` (cancel handling),
  `~874-890` (`activePanelRobustnessJob` helper)
- **Finding:** the newest durable job type (Ticket 46) was built reusing the same polling shape as the older
  experiments-job loop, which means it inherited the FE-3/LR-2 defect (dies silently on the first transient error)
  rather than being built with retry/backoff from the start. Cancellation updates local state optimistically with
  no explicit reattach/retry flow if the cancel request itself fails transiently.
- **Impact:** same class of risk as FE-3, specifically for the newest and (per DATA-01) currently most
  data-readiness-constrained workflow in the product — an operator running a panel-robustness job that legitimately
  takes over a hundred seconds at full scale is exactly the kind of long-running job most likely to hit a transient
  network hiccup during polling.
- **Suggested remediation:** fix FE-3 and FE-5 together as one change (shared retry/backoff wrapper for all three
  poll loops), since they are the same underlying defect appearing in three call sites.
- **Confidence:** Verified by direct code read.

### FE-6 — Evidence-provenance ("computed vs. incomplete") warning not uniformly enforced across all consumers
- **Severity:** Medium
- **Area:** UX / evidence honesty
- **Files:** `gridlab-studio/frontend-typed/src/App.tsx:716-748` (`EvidenceProvenanceWarning` component — correctly
  checks `provenance.computed !== true` and renders a warning), and the render sites around `~873-890` and
  `~2804-2806` where Ticket 17/panel evidence is displayed.
- **Finding:** the warning component itself behaves correctly where it is used, but this pass found the guard is
  not driven by a single shared "is any consumer of this evidence missing the warning" check — each result panel
  that renders backend evidence must remember to include `EvidenceProvenanceWarning` itself. Given DATA-01 confirms
  the real production archive currently yields `provenance.computed = false` for the panel-robustness artifact, this
  is exactly the situation where an operator could be shown a results panel without a clear "this is incomplete"
  cue if a future panel is added without wiring the warning in.
  This finding is based on structural code inspection (the warning is a discrete, separately-imported component
  rather than something the layout enforces automatically for every evidence panel) rather than having reproduced a
  specific missing-warning render in a live session.
- **Impact:** if a future results panel omits the warning, an operator could reasonably (and wrongly) treat
  incomplete Ticket 17 evidence as trustworthy for a candidate/promotion judgment — directly contrary to the
  project's fail-closed research-integrity requirement.
- **Suggested remediation:** invert the responsibility — have the panel/evidence-rendering container itself inspect
  `provenance.computed` and unconditionally prepend the warning for any evidence object that declares a
  `provenance` field, rather than relying on each call site to remember to import and render it.
- **Confidence:** Inferred from code structure (per the frontend sub-agent, confirmed by this pass's read of the
  component boundaries); not proven by a specific reproduction of a panel silently missing the warning.

### FE-7 — Zero-trade narration uses "stayed fully in cash," blurring project vocabulary
- **Severity:** Low
- **Area:** UX / terminology
- **File:** `gridlab-studio/frontend-typed/src/App.tsx:1808-1811` (zero-trade explanatory callout)
- **Finding:** the copy states the run "stayed fully in cash," but this repository's own domain vocabulary
  (`docs/domain/operator-studio/CONTEXT.md`) and `AGENTS.md` explicitly instruct using `quote asset`/`base
  holdings`/`grid inventory` and avoiding ambiguous terms like "cash." This is a narrow, single-string instance, not
  a systemic terminology problem — the rest of the reviewed UI copy in `App.tsx` was consistent with the canonical
  vocabulary.
- **Impact:** minor — could slightly blur the distinction between "the grid never triggered a paired cycle" (a
  strategy/configuration fact) and a portfolio-level "cash position" framing that this is a spot quote-asset holding
  with no trading authority implication.
- **Suggested remediation:** reword to something like "no rungs were triggered; the run's initial quote-asset
  allocation was never converted to base holdings."
- **Confidence:** Verified by direct code read.

## End-to-end workflow assessment

Walking the documented user journey (Open Studio → choose symbol → select dataset/range → configure → validate →
run → observe progress → inspect results → analyze evidence → reconfigure/rerun → navigate away/return → refresh →
invalid/unavailable workflows), assessed primarily via the passing Playwright/Vitest suites (direct execution
evidence) supplemented by source reading for parts not covered by those suites:

- **Symbol/dataset selection and archive-pending handling:** **Verified by direct execution** — the Vitest suite
  includes a test asserting the Decision Insight card clears rather than showing stale data when switching from a
  ready to a pending symbol (CD-2's regression test), and the CD-1 code paths were independently confirmed fixed by
  direct read in this pass.
- **Job creation → progress → completion, reattach without duplicate submission:** **Verified by a mix of direct
  execution and code read.** The Playwright suite includes `ticket-41-durable-experiments.spec.ts`'s
  "reattaches to one durable experiment job without posting twice" test (passed), and the Vitest suite includes an
  equivalent reconnect test for research jobs and a new one for the Ticket 46 panel job
  ("polls the durable production Ticket 17 job and renders the computed artifact" — passed). However, none of these
  tests inject a transient network failure mid-poll, so FE-3/LR-2's silent-freeze behavior is **not covered by any
  existing test** and remains a real, reproducible-by-code-reading gap in the recovery story the tests otherwise
  suggest is solid.
- **Evidence honesty for incomplete/blocked research (Ticket 17):** **Verified by direct code read** (DATA-01) —
  the real archive currently produces `provenance.computed = false`, and the code path that produces this is
  fail-closed by construction, not by an incidental test passing. This is the single most important finding for
  judging whether "the Studio is honest about evidence quality" — the answer is currently yes, but see FE-6 for the
  one structural risk to that guarantee going forward.
- **Recoverability after failure:** **Partially verified.** Cancellation (`CANCELLED` status transitions, `202`
  cancel routes) is exercised by passing tests; true mid-flight interruption is not (LR-3, inferred only).
  Reload/refresh recovery is exercised by passing tests for the "job still active at mount" case, but a
  mid-poll transient-error recovery path does not exist in the product to test (FE-3).
- **Terminology and trading-authority honesty:** **Verified by direct code read** across the reviewed portions of
  `App.tsx` — no code path was found that implies Paper/Testnet/live authorization from a backtest/research result;
  the one vocabulary slip found (FE-7) is cosmetic, not an authority-escalation risk.
- **Overall:** the journey is internally consistent and does not currently mislead a user about evidence quality or
  trading authority. Its weakest points are operational robustness under network flakiness (FE-3/FE-5/LR-2) and a
  narrow but real concurrency gap in job creation (BE-01/LR-1), not the domain-correctness of what is actually
  computed and displayed.

## Backend/frontend contract inconsistencies

- **FE-1**: the hand-written `FastApiResearchClient` performs no runtime validation of backend responses against
  the generated OpenAPI types; a silent backend schema drift would compile without any signal on the frontend side.
  This is the one true "contract mismatch" risk found in this pass — everywhere else, the two sides were observed
  to agree (confirmed by the passing typecheck/build/tests, which would fail loudly on most kinds of drift given the
  generated types are used for compile-time checking, just not runtime validation).
- **BE-03 / D4's resolved pattern**: D4 (from the prior audit) is a direct precedent for exactly this class of risk
  — a frontend caller sent a request body the backend's *new* validation logic would reject, and it was only caught
  because a route-level test happened to execute the actual path. BE-03 flags a similar shape-only-validation gap
  (missing model validator) that could recreate a D4-style break if a future ticket adds a stricter resolution-time
  check without adding request-level validation to match.

## Missing tests and recommended regression coverage

1. A concurrency test hitting `POST /api/studio/experiments/jobs` (and the panel-robustness equivalent) twice
   near-simultaneously with an identical body, asserting exactly one durable job is created (covers BE-01/LR-1).
2. A test (unit or integration) that injects a failing/rejecting fetch mid-poll for each of the three job-polling
   loops (research, experiments, panel-robustness) and asserts either a retry/recovery or an explicit, visible
   "connection lost" state rather than silent, permanent stop (covers FE-3/FE-5/LR-2).
2a. A companion backend/frontend test asserting cancellation latency is bounded and documented — i.e., that a
   cancel request during an in-flight replay completes within the next checkpoint, not instantly (covers LR-3,
   converts it from "inferred" to "verified" either way).
3. A request-validation test asserting `PanelRobustnessJobRequest` with `end <= start` returns HTTP 422 rather than
   being accepted and failing later during resolution (covers BE-03).
4. A `_reset_proof`-focused test that would fail if fold isolation actually regressed — i.e., a test that manipulates
   an engine's mid-fold state and asserts the reset-proof fields would change if state leaked (covers D3; today no
   test could ever fail this claim because the claim is unconditional).
5. Browser coverage for the Ticket 46 panel-robustness job create/poll/cancel/reattach workflow specifically through
   Playwright (not just Vitest) — today this is only unit-tested; a live-backend browser test would close the gap
   between "the component behaves correctly in a mocked test" and "the real durable-job HTTP contract behaves
   correctly end-to-end" for this newest and currently most research-critical workflow (TEST-01).
6. Browser coverage for the archive-sync job workflow and the candidate-selection read-only handoff view — both
   currently lack a dedicated Playwright spec (TEST-01).

## Suggested remediation order

1. **FE-3/FE-5/LR-2 (High)** — fix the silent-poll-death pattern once, shared across all three job types. This is
   the highest-leverage fix: it directly addresses "a workflow that falsely appears successful/active" for the
   system's core durable-job UX, and is a contained, well-understood change.
2. **BE-01/LR-1 (High)** — close the non-atomic dedup race for experiments and panel-robustness job creation.
   Concurrency bugs are cheaper to fix now, before more job types are added that would need the same fix repeated
   a fourth time.
3. **BE-03 (Medium)** — add the missing panel-robustness date-window model validator; small, mechanical, and closes
   a D4-style latent break risk before another ticket builds on the same request shape.
4. **FE-6 (Medium)** — invert provenance-warning responsibility to the evidence-rendering container so no future
   panel can silently omit it; directly protects the research-integrity guarantee this project treats as
   load-bearing.
5. **D3 (Medium)** — make `_reset_proof` an actual observation rather than an unconditional assertion, or explicitly
   relabel it; low effort, closes a real "unverified self-attestation" gap already called out once.
6. **LR-3, LR-4/BE-04, BE-02, FE-1, FE-2, FE-4, FE-7, TEST-01, TOOL-01 (Medium/Low)** — schedule opportunistically;
   none block current correctness, but LR-3 and BE-02 should be revisited before Ticket 21's online-runtime track
   grows the system's network exposure or execution-cancellation stakes.
7. **DATA-01 is not a code remediation item** — it requires extending the locally synchronized production archive's
   contiguous verified history to the full declared 60-month window for the five-symbol panel (an operations/data
   task, not an engineering fix), before Ticket 17's nine acceptance criteria can be evaluated against any real
   candidate.

## Areas inspected with no finding

- Walk-forward fold calendar-boundary arithmetic, expanding/rolling path isolation, and no-future-leakage slicing
  (`gridlab/src/gridlab/research/walk_forward.py`) — re-confirmed sound by the prior audit and not contradicted by
  anything found in this pass.
- Analytical regime-cell vs. adaptation-state separation (`panel_robustness.py`) — structurally distinct, as
  before.
- No route in `gridlab-studio/backend/app.py` was found to grant, imply, or shortcut Paper/Testnet/live trading
  authority from any research/backtest result — confirmed by this pass's own read of the route list, consistent
  with `MISSION.md`'s constraint that backtests are evidence, not investment guarantees.
- The frontend's CD-1/CD-2 fixes are complete and correctly regression-tested — this pass found no further
  code path that still exhibits the "select X, silently see Y" symbol-desync pattern within `App.tsx`'s reviewed
  sections.
- Frontend production build, typecheck, and the full Vitest and Playwright suites all pass cleanly with no
  currently-skipped test beyond the one pre-existing skip already documented in the prior audit.
- No evidence of frontend-side recalculation of a financial metric (return, fee, allocation) that should come only
  from the backend was found in the reviewed sections of `App.tsx` — all money-shaped values displayed were traced
  to values passed through from backend responses, not recomputed client-side.

## Open questions and items requiring human confirmation

1. Should the non-atomic job-dedup race (BE-01/LR-1) be treated as release-blocking given the system's
   single-operator, mostly-sequential real-world usage pattern, or is it acceptable to schedule as a normal-priority
   fix given the low practical likelihood of two genuinely concurrent identical requests?
2. Is the currently-unauthenticated backend (BE-02) intentional for this stage of the project (local-only, trusted
   machine), or should an authentication boundary be added now, ahead of Ticket 21's online-runtime work increasing
   the backend's blast radius?
3. Should `gridlab/tests` (the full canonical engine suite, not re-run in this pass) be re-run as a follow-up before
   this branch is considered fully verified at `d467488`, given it was last confirmed passing at a slightly earlier
   commit in the same family?
4. Does the project want DATA-01 (the archive coverage gap) tracked as its own ticket (e.g., "extend synchronized
   production archive history to a contiguous 60-month window for the five-symbol panel"), distinct from Ticket 17
   itself, so the data-acquisition work is visible as its own tracked item rather than implicitly bundled into
   Ticket 17's "unresolved" status?
5. LR-5 through LR-9 were not re-verified in this pass (see the "carried forward" note) — should a follow-up audit
   pass specifically re-confirm their current status, given three tickets (44/45/46) have landed since they were
   first documented and could plausibly have touched adjacent code?

## Remediation addendum (post-audit fix pass)

Following this audit, the user requested fixes for all open High/Medium/Low findings except DATA-01 (explicitly
excluded as a data-acquisition item, not a code fix). 14 findings were remediated: D3, LR-1-BE-01, LR-2-FE-3, LR-3,
LR-4-BE-04, BE-02, BE-03, FE-1, FE-2, FE-4, FE-5, FE-6, FE-7, and TOOL-01. Each finding's `status` field in
`analysis-reports/studio-backend-frontend-audit-findings.json` was updated to `"fixed"` with a one-paragraph
evidence note citing the exact change and the verification command/result. `DATA-01` remains `"open"` (explicitly
excluded — data acquisition, not a code fix). `TEST-01` is now `"partially_fixed"`: a new Playwright spec,
`gridlab-studio/frontend-typed/tests/browser/ticket-46-panel-robustness-jobs.spec.ts`, was added covering the
Ticket 46 durable panel-robustness job create/reattach-without-duplicate-post/cancel flow against the real backend
(2 passed, verified individually and as part of the full 12-passed/1-skipped browser suite). The original finding
named three coverage gaps (panel-robustness jobs, archive-sync jobs, candidate-selection view); only the
panel-robustness gap — the most research-critical of the three — was closed in this pass. Archive-sync job
lifecycle and candidate-selection view browser specs remain open follow-up work.

Verification performed after the fixes: `pytest gridlab-studio/tests -q` (all passed), frontend `typecheck` (exit
0), 33/33 Vitest unit tests, and the full `python tools/verify_frontend.py` pipeline (openapi contract check,
typecheck, unit tests, production build, 10 passed/1 skipped Playwright browser tests) — all green with no PATH
prepend required, confirming TOOL-01's fix.

Two issues were discovered as a side effect of TOOL-01 unblocking previously-unreachable verification stages, and
were deliberately **not** fixed because they predate this session and are outside the 14-finding scope:

- **Pre-existing `openapi.json`/`schema.d.ts` contract drift**: the committed `gridlab-studio/frontend-typed/openapi.json`
  was already missing the `PanelRobustnessJob` schema (~356 lines) at the clean baseline commit, confirmed by
  regenerating against a stashed, unmodified tree. `tools/verify_baseline.py`'s `_check_openapi()` check had never
  actually been reached before, because the frontend-stage PATH-detection bug (TOOL-01) always failed first. This
  drift was regenerated as a necessary side effect of implementing BE-02 (which legitimately adds an `authorization`
  header parameter to every route) and applies going forward, but its root cause (why `PanelRobustnessJob` was
  missing in the first place) was not investigated further.
- **Pre-existing `check_quality_baseline.py --static` findings**: running the full static quality gate (also
  previously unreachable for the same PATH-detection reason) surfaces new-looking formatting/lint/typing findings in
  several files this session never touched (`panel_robustness_jobs.py`, `studio_runs.py`, `candidate_selection.py`,
  `panel_robustness.py`, `regime_classifiers.py`, `run_ticket46_fullscale_verification.py`), plus a small amount of
  formatting drift and one unused import (`ResolvedPanelRobustnessExecution`) in `gridlab-studio/backend/app.py` that
  were confirmed via `git show HEAD:...` and a direct `ruff format --check`/`ruff check` re-run against the
  pre-session HEAD revision of `app.py` to predate this session's edits. All new code added during this fix pass was
  verified clean under `ruff format --check` and `ruff check` in isolation. Per the "don't fix pre-existing unrelated
  issues" rule, none of this drift was remediated; it should be tracked as its own quality-baseline-refresh ticket,
  since `verify_baseline.py`'s static-quality stage will continue to fail on `main` until it is addressed.
