# 59 — Integrate comparison, robustness, and audit evidence

**What to build:** Complete the selected candidate's Results analysis with
compatible comparisons, walk-forward and cross-symbol evidence, regime and
adaptation attribution, adverse execution/stress evidence, and an auditable gate
matrix composed from backend-owned artifacts.

**Blocked by:** 55 — Store and reuse identified benchmark results; 57 —
Consolidate completed work in Results; 82 — Bind reusable research evidence to
source and execution identity; 83 — Preserve search failures and project
admissibility consistently.

**Status:** in-progress — implementation and Results presentation are committed on `codex/ticket-59-robustness-evidence` (not merged). Comparison, provenance/freshness, gate-matrix behavior, and incomplete-calendar regime-cell classification have focused coverage; actual Search-to-candidate evidence remains blocked by workstation-bound capacity admission and has not reached Ticket 17. See the continuation Answer below.

## Frontend target (Research Studio V2)

Implement the Performance, Regimes & adaptation, Robustness, Evidence & audit,
and Compare sections of the selected-result workspace in
`frontend-research-v2`. Follow `research-studio-v2-ui-contract.md`; preserve the
exact project/result context and do not extend the separate Classic Research
destinations. Backend artifacts and gates remain authoritative.

## Current problem

Evidence & audit, Compare, and candidate results are currently separate. Some
required research evidence is expensive and durable, and current archive coverage
may honestly leave sections incomplete. The new Results view must compose these
facts without weakening fail-closed semantics or confusing analytical regime
cells with trading adaptation states.

## Required behaviour

- Compare up to a bounded number of backend-declared compatible results using
  aligned columns or small multiples. Show exact compatibility dimensions and
  reasons for exclusion.
- Present rolling-primary walk-forward evidence separately from expanding-window
  sensitivity, including fold windows, reset proof, allocation-normalized results,
  fees, paired cycles, identities, and failure reasons.
- Present cross-symbol panel breadth, nine analytical market-regime cells, five
  distinct adaptation states, coverage, concentration, buy-and-hold attribution,
  realized-cycle evidence, adverse settings, combined stress, invariants, and
  exact gates from computed artifacts.
- Preserve the distinction between `provenance.computed`, populated regime cells,
  and calendar/regime coverage completeness. An honestly unobserved cell is not
  the same as an uncomputed section.
- Long-running missing evidence uses the existing durable job path and reconnects
  into the open Results page. Existing exact artifacts are reused by identity.
- The gate matrix is backend-owned, non-compensating, and has no composite trust
  score or browser override. Failed or missing prerequisites remain visible.
- Every summary cell links to artifact identity, upstream identities, status,
  freshness, evidence kind, dimensions, and exact failure reasons.

## Acceptance criteria

- [x] Compatible results can be compared and incompatible ones cannot be silently
  aligned or ranked. *Backend comparison groups only exact compatible identities
  and returns explicit exclusions; route and Results UI tests pass. The live
  browser workflow did not reach an actual Search result.*
- [ ] Walk-forward, panel, regime, adaptation, concentration, benchmark, stress,
  and invariant sections render from their exact backend artifacts. *Partial:
  backend projection and V2 presentation cover rolling-primary and expanding
  sensitivity separately, buy-and-hold/paired-cycle attribution, panel breadth,
  regimes, adaptation, stress, concentration, and invariants. No bound
  candidate-produced artifact was retrieved in this continuation.*
- [x] The UI visibly distinguishes computed-but-empty, incomplete/unverified,
  fixture/development, stale, and failed evidence. *Backend freshness and
  provenance states are separately projected; stale, computed-empty, and
  incomplete-calendar Results regressions pass. Actual candidate evidence was
  not available in the browser run.*
- [ ] Required missing evidence can be submitted/reconnected as a durable job
  without losing the selected result context. *The route and polling/reconnect
  UI are implemented and covered by focused tests; the live workflow was blocked
  before a Search job or candidate-specific robustness job could be submitted.*
- [x] Gate failures cannot be overridden or hidden by superior return.
- [ ] Materially different configurations still produce materially different
  evidence through the real producer path. *Partial: Ticket 17 configuration
  sensitivity tests execute the real producer on synthetic fixture inputs, but
  no exact Search candidate was bound to that producer.*
- [ ] Focused artifact/route tests, evidence composition tests, comparison UI
  tests, and real-backend browser coverage verify the slice. *Backend/producer
  tests and V2 Results/client tests pass. The real-backend browser scenario ran
  against the isolated project but stopped at Search preview because current
  workstation capacity evidence is not admissible; candidate evidence,
  comparison, and reconnect presentation were not reached.*

## Non-goals

- Do not lower panel coverage, fold, cost, allocation, or gate requirements to
  populate the screen.
- Do not claim incomplete current archive evidence is promotion-ready.
- Do not perform candidate handoff or open the locked promotion holdout.

## Verification and handoff

Run the narrow evidence tests first; avoid repeating full-scale panel work unless
the changed seam requires it. Report exactly which paths were real, reduced-scale,
fixture-backed, cached, or unavailable and retain fail-closed findings.

The primary agent owns research-integrity semantics, provenance, compatibility,
gate composition, integration, review, and final acceptance. It may use GPT-5.4
mini or another cheaper capable worker for bounded presentation or focused test
tasks, but must review every delegated change and personally verify the complete
acceptance criteria.

## Required branch, commit, merge, and next ticket

- Integration base: `codex/regime-aware-research-studio-migration`, with Tickets 55 and 57 merged
- Feature branch: `codex/ticket-59-robustness-evidence`
- Required commit message: `feat(studio): integrate robustness and audit evidence`

```powershell
git switch codex/regime-aware-research-studio-migration
git status --short
git switch -c codex/ticket-59-robustness-evidence
```

After implementation and focused verification, resolve this ticket with its
evidence-backed `Answer`, stage only ticket-owned files, create the required
commit, and confirm a clean feature branch. If Ticket 58 landed concurrently,
merge the updated integration branch into this feature branch and rerun affected
tests before integration. The integrator then runs:

```powershell
git switch codex/regime-aware-research-studio-migration
git merge --no-ff codex/ticket-59-robustness-evidence
git status --short
```

Report `COMPLETE` or `BLOCKED`, branch, commit SHA, integration status, tests,
warnings, and risks. If complete and merged, Ticket 60 is the next ticket.

## Historical Answer — 2026-12-01 (state at commit 0746319; superseded)

At the time of this earlier report, the work was **partially implemented, not merged.** Branch
`codex/ticket-59-robustness-evidence`, commit `0746319`
(`feat(studio): integrate robustness and audit evidence`), fast-forwarded to
integration base `3e33913` (the prior branch had no unique commits). The
committed slice covers the candidate-to-Ticket 17 binding, backend gate matrix,
durable submission/reconnection, and the Robustness, Regimes & adaptation,
Evidence & audit, and Compare sections. Remaining acceptance items are listed
below.

Implemented (user-selected approach A, fail-closed):

- `backend/research_candidate_binding.py`: the reviewed Search trial's effective
  configuration is rebuilt in the backend. Unmapped keys (`UnmappedFieldError`),
  values that change on conversion (`LosslessConversionError`), and engine
  parity drift between `GridLabRunRequest` and `BacktestRequest` forms
  (`BacktestSpec` equality, `EngineParityError`) all fail closed. The rebuilt
  identity must equal the trial's recorded engine identity. Dataset/range must
  match the bound selection. Symbol and window come from the archive, and an
  unverified development window is refused rather than submitted.
- `PanelRobustnessCandidateBinding` joins the panel request identity only when
  present, so unbound cache keys are unchanged. The generic panel POST rejects a
  caller-supplied binding with 400.
- `backend/research_candidate_evidence.py`: each canonical manifest gate is
  evaluated independently as PASSED/FAILED/MISSING, with no score or offset.
  Provenance `computed`, populated regime cells, and coverage flags remain
  separate.
- Routes: `GET .../trials/{ordinal}/evidence` and
  `POST .../trials/{ordinal}/robustness-job` (202, reuse by exact cache key).
- V2 Results: Robustness gate matrix and job status with polling, regime cell
  and adaptation tables, binding/identity panel, and compatibility dimensions.
  The frontend stores no identities, eligibility, or metrics.

Verification (worktree `backtester-ticket59`, clean at commit):

- `pytest gridlab-studio/tests/test_ticket59_candidate_evidence.py`: 22 passed.
- Affected backend suites (ticket 18/46/56/57/64/73/76/83/92/95/97/98/99/104/105):
  only three failures, identical on base `3e33913`:
  `test_ticket46_panel_job_cancellation_and_resume_are_durable`,
  `test_ticket46_real_production_loader_path_yields_computed_true`,
  `test_ticket57...::test_result_identity_binds_the_persisted_evidence_payload`.
- V2 (`frontend-research-v2`): `typecheck` passed; `vitest` 84 passed; `build`
  passed. `test:browser`: 6 passed, 4 failed (Data/configuration flows). Base
  copy shows the identical 4 failures.
- Classic (`frontend-typed`): one GridLabPanel divergence-note test fails;
  identical on base.
- `tools/verify.py` selected the frontend profile and stopped at that
  pre-existing Classic failure.

Capacity boundary: `app.py` and `schemas.py` are in
`research_capacity._CAPACITY_IMPLEMENTATION_SOURCE_PATHS`, so this change
invalidated the Ticket 92/105 qualification and Search preview was refused as
"capacity evidence is not valid". Requalification
(`tools/qualify_ticket92.py`, status `BOUNDED`, 13 s) was run; the regenerated
`analysis-reports/research-capacity-qualification.{json,md}` is in the same
commit. Ticket 83's test is also sensitive to any tracked-file change in a
dirty tree (pre-existing; reproduced on base).

Evidence classes: real — binding identity and engine parity on the real default
regime-aware configuration. Fixture-backed — composition tests use synthetic
artifacts built from the canonical manifest. Hand-authored Ticket 57 fixture —
route test, which fails closed as unbindable. Not executed — a full Ticket 17
producer run for a bound candidate, and any real-backend browser test of the new
evidence flow.

Remaining before Ticket 59 can be resolved: multi-candidate Compare with
compatibility exclusions; rolling-primary vs expanding-window separation with
reset proof and fold geometry; buy-and-hold and realized-cycle attribution
display; explicit stale and fixture/development classification; a full bound
producer run showing materially different evidence; and real-backend browser
coverage. The Ticket 60 handoff must not begin until this ticket is resolved.

## Continuation Answer — 2026-12-01 (partial; ticket remains open)

**Status: BLOCKED, not merged.** Worktree
`C:\Users\W4TV5V8\PROJECTS\Codex\backtester-ticket59`, branch
`codex/ticket-59-robustness-evidence`, is based on
`codex/regime-aware-research-studio-migration` at `3e33913`. The previous
implementation was `657a67c`; this continuation added the Results comparison,
walk-forward/attribution, stale-evidence presentation, and isolated browser
scenario in `22f4e3e`. Capacity source identity was refreshed in `e89be60`;
`7f8bc92` adds the incomplete-calendar regime-cell classification regression
and fix. Nothing was merged.

**Implemented:** multi-candidate comparison uses backend compatibility groups
and exact exclusion reasons; the V2 Results workspace presents rolling-primary
and expanding-sensitivity evidence separately, benchmark and realized
paired-cycle attribution, provenance/freshness, and the existing backend-owned
non-compensating gate matrix. Candidate binding, engine parity, exact cache
identity, caller-binding rejection on the generic panel route, and durable job
submission/reconnect remain fail-closed. No browser-side financial or gate
calculation was added.

**Focused verification:**

- `.\.venv\Scripts\python.exe -m pytest gridlab-studio\tests\test_ticket59_candidate_evidence.py gridlab\tests\test_ticket17_panel_robustness.py -q` — passed; includes comparison/exclusion, stale classification, separate walk-forward paths, producer sensitivity, and gate regressions. Producer sensitivity uses synthetic fixture input, not a bound Search candidate.
- From `gridlab-studio\frontend-research-v2`, `pnpm exec vitest run src/components/ResultsWorkspace.test.tsx src/research/client.test.ts` — 26 passed.
- From `gridlab-studio\frontend-research-v2`, `pnpm run typecheck` — passed.
- `tools/qualify_ticket92.py` ran against the committed Search source identity (`sha256:da2dede46b8d091355350477e82085911e273e34981d48c6f0de73c4d3a671b7`) and remeasured the bounded 32-trial production Search path. Its output was `BOUNDED`, but the report retains Ticket 79's workstation identity for Windows 11 build `10.0.26200`; the current host reports `10.0.26300`. `load_capacity_calibration()` therefore returns `ENVIRONMENT_SPECIFIC`, and the backend correctly refuses Search. The report was not represented as current-host admission evidence.
- `.\.venv\Scripts\python.exe tools\verify.py --profile research-integrity --workers 2` — exit 1 at the static quality baseline after version/architecture checks; the research-integrity pytest phase was not reached. The reported formatting/lint/type findings were not independently classified as baseline or Ticket 59 regressions.

**Actual integration reached:** `tools/verify_research_e2e.py --profile smoke --source-archive C:\Users\W4TV5V8\PROJECTS\Codex\backtester\gridlab-studio\.studio\production-archive --report-dir <isolated-temp-dir>` created and reopened a validation-only project, copied and bound one checksum-verified pre-holdout `SOLEUR` monthly partition (`2021-05`, `source_kind=monthly_archive`), saved configuration, ran a benchmark, and completed a separate durable canonical GridLab run. Search planning was blocked before Search submission: `capacity evidence is not valid for the current workstation/source identity`. Search trial accounting was 0 executed; immutable Search artifacts, candidate binding, Ticket 17 submission/persistence/retrieval, and actual gate evaluation were not reached. The smoke archive contains one month, so it is also not a valid 48-month panel-development input.

The isolated Playwright test `tests/browser/ticket-59-candidate-evidence.spec.ts`
started the real API and Vite servers against that run-local database/archive,
opened the project, and reached the Search preview API. It failed at the
precondition `searchPlan.valid` with the same capacity refusal; no Search job
was created and it did not reach candidate evidence, durable robustness polling,
comparison presentation, or refresh/reconnect. This is a real-backend
blocked-run result, not a passing end-to-end producer test. The actual Ticket 17
producer has only been exercised separately with synthetic test fixtures.

**Follow-up regime-cell classification:** The Results view previously inferred
"Computed, no observations" from section-level `robustness.computed` alone.
`ResultsWorkspace.tsx` now requires complete calendar coverage and an
`INSUFFICIENT_COVERAGE` cell status before using that label; incomplete calendars
are shown as unverified, and other cell statuses are not presented as empty.
The regression was added first and failed against the old renderer.

From `gridlab-studio/frontend-research-v2`:

- `pnpm exec vitest run src/components/ResultsWorkspace.test.tsx src/research/client.test.ts` — 27 passed.
- `pnpm run typecheck` — passed.

**Standards/specification reviews** used
`git diff codex/regime-aware-research-studio-migration...HEAD`. Standards found
no hard documented-standard violation and one judgement-call
`Divergent Change` smell: `ResultsWorkspace.tsx` now contains several Results
evidence renderers. Extraction was deferred to avoid broadening this blocked
ticket follow-up. The spec review found the bound producer/browser path blocked
before Search and per-summary-cell upstream-artifact navigation incomplete; it
found no unrelated scope creep or incorrect behavior in the regime-cell fix.

This UI-only fix does not change the declared backend Search capacity identity.
Capacity refresh guidance is recorded in
`docs/testing/research-e2e-validation.md`: a Ticket 92 refresh alone reuses
historical Ticket 79 raw measurements and cannot make a changed workstation
identity admissible. Refresh the raw Ticket 79 measurements on the new host
before rerunning Ticket 92. No capacity gate was bypassed.

Known unrelated baseline failures remain as recorded in the earlier Answer:
Ticket 46 (two tests), Ticket 57 (one test), four V2 browser failures, one
Classic GridLabPanel test, and Ticket 83's dirty-tree sensitivity. They were not
remediated here. No locked holdout data was consumed, no operational or trading
authority was granted, and Ticket 107 and online-runtime worktrees/files were
not modified. Ticket 60 remains blocked by open Ticket 59 (and Ticket 58); do
not begin it from this partial state.

Per-summary-cell navigable links to upstream artifact records remain
unimplemented; displayed identity/provenance facts do not satisfy the required
audit navigation. The actual bound producer and browser workflow remain the
blocking acceptance seams. Ticket 59 therefore remains in-progress, and this
Answer does not resolve it.