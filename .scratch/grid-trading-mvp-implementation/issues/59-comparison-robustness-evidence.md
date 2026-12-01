# 59 — Integrate comparison, robustness, and audit evidence

**What to build:** Complete the selected candidate's Results analysis with
compatible comparisons, walk-forward and cross-symbol evidence, regime and
adaptation attribution, adverse execution/stress evidence, and an auditable gate
matrix composed from backend-owned artifacts.

**Blocked by:** 55 — Store and reuse identified benchmark results; 57 —
Consolidate completed work in Results; 82 — Bind reusable research evidence to
source and execution identity; 83 — Preserve search failures and project
admissibility consistently.

**Status:** in-progress — binding, gate-matrix, durable-submission, and Robustness/Regimes/Evidence/Compare slice committed on `codex/ticket-59-robustness-evidence` (not merged); acceptance is only partially met. See the Answer below.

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

- [ ] Compatible results can be compared and incompatible ones cannot be silently
  aligned or ranked. *Partial: benchmark compatibility dimensions and exclusions
  are rendered; multi-candidate Compare is not implemented.*
- [ ] Walk-forward, panel, regime, adaptation, concentration, benchmark, stress,
  and invariant sections render from their exact backend artifacts. *Partial:
  gates, regime cells, adaptation states, concentration, stress, invariants, and
  panel symbols render. Rolling-primary vs expanding separation and
  buy-and-hold/realized-cycle attribution are not rendered.*
- [ ] The UI visibly distinguishes computed-but-empty, incomplete/unverified,
  fixture/development, stale, and failed evidence. *Partial: computed-empty,
  unverified, and failed states are distinct; stale is not classified.*
- [x] Required missing evidence can be submitted/reconnected as a durable job
  without losing the selected result context.
- [x] Gate failures cannot be overridden or hidden by superior return.
- [ ] Materially different configurations still produce materially different
  evidence through the real producer path. *Partial: distinct candidates yield
  distinct binding, request, and cache identities; the full Ticket 17 producer
  was not run for a bound candidate in this ticket.*
- [ ] Focused artifact/route tests, evidence composition tests, comparison UI
  tests, and real-backend browser coverage verify the slice. *Partial: backend,
  route, and V2 Results UI tests pass; no real-backend browser test covers the
  new evidence flow.*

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

## Answer — 2026-12-01 (partial; ticket remains open)

Status: **partially implemented, not merged.** Branch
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