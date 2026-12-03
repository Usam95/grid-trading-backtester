# 59 — Integrate comparison, robustness, and audit evidence

**What to build:** Complete the selected candidate's Results analysis with
compatible comparisons, walk-forward and cross-symbol evidence, regime and
adaptation attribution, adverse execution/stress evidence, and an auditable gate
matrix composed from backend-owned artifacts.

**Blocked by:** 55 — Store and reuse identified benchmark results; 57 —
Consolidate completed work in Results; 82 — Bind reusable research evidence to
source and execution identity; 83 — Preserve search failures and project
admissibility consistently.

**Status:** resolved and merged (2026-12-02) into `codex/regime-aware-research-studio-migration` at `d5579ee8055b72ae05519ff1f11b59563d018315`. Required feature commit: `4ec7db50cbfd10c21aede3a059433fe7c6d4c3ac`. See the latest Answer.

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
  aligned or ranked. *Backend exact-identity comparison tests pass; the real
  two-candidate browser run opened Compare and showed explicit exclusions for
  both Search summaries because `paired_cycles` provenance was unverified.*
- [x] Walk-forward, panel, regime, adaptation, concentration, benchmark, stress,
  and invariant sections render from their exact backend artifacts. *Both real
  candidate-bound artifacts have eight computed required sections and no
  unverified sections; the browser loaded Performance, Regimes & adaptation,
  Robustness, Evidence & audit, and Compare. The buy-and-hold benchmark was
  executed and bound in the same project.*
- [x] The UI visibly distinguishes computed-but-empty, incomplete/unverified,
  fixture/development, stale, and failed evidence. *Focused backend/Results tests
  cover the distinct states; the production artifact is `COMPUTED`, while its
  unobserved ninth regime cell and failed economic gates remain explicit.*
- [x] Required missing evidence can be submitted/reconnected as a durable job
  without losing the selected result context. *The production browser reloaded
  after submission, reattached to the same candidate-specific job, retrieved
  the sealed artifact, and then exercised exact-identity cache reuse.*
- [x] Gate failures cannot be overridden or hidden by superior return.
- [x] Materially different configurations still produce materially different
  evidence through the real producer path. *The actual Search candidates produced
  distinct Ticket 17 artifacts: combined stress flow result was `0` for ordinal
  0 and `0.013602384090943609` for ordinal 1, with distinct configuration and
  execution identities.*
- [x] Focused artifact/route tests, evidence composition tests, comparison UI
  tests, and real-backend browser coverage verify the slice. *Final focused
  backend tests pass, V2 Results/client tests and typecheck pass, and the fresh
  production-path browser run passed with reattachment, two computed artifacts,
  gate presentation, exact reuse, per-cell audit navigation, and Compare.*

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
warnings, and risks. Ticket 60 remains blocked by Ticket 58 after this merge;
do not start it until Ticket 58 is resolved.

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

## Continuation Answer — BLOCKED

**Ticket 59 remains blocked and unmerged** on
`codex/ticket-59-robustness-evidence`, based on integration commit
`3e3391339446d97437637f032818a73087d2a912`. No Ticket 60 work was started.
The remaining blocker is now specific: a real Search candidate reached the
candidate-bound Ticket 17 producer, but the canonical production archive cannot
provide the four complete 48-month panel members required to compute its
evidence. Capacity admission is no longer blocking.

### Integration integrity and prerequisite findings

Tickets 100, 101, 102, and 103 are resolved and their implementation commits
(`ea4925e`, `c261512`, `2c62054`, and `142b02c`) are ancestors of the current
integration branch. Their focused producer, development-boundary,
execution-identity, atomic-holdout, and compiled-parity tests passed in this
continuation.

Ticket 100 changed canonical execution causality, so historical Ticket 17
artifacts from the old engine are invalid for current candidate decisions. The
browser run below used the current producer identity; it did not reuse those
historical results. Ticket 101's backend producer snapshots only through
`development_end`, passes only the development slice to the producer, and
sanitizes the locked-holdout projection. The actual result reported
`NOT_EVALUATED`, `values_exposed=false`, and no holdout dataset identity. The
Search input was the declared pre-boundary range
`[2025-06-01, 2025-07-01)`. Ticket 102 binds the candidate gates to exact
execution identity. Ticket 103's durable holdout-consumption/admission route
was not invoked. No locked promotion-holdout values were loaded, evaluated,
returned, or used.

No unresolved defect in Tickets 100–103 invalidated the new producer result;
the result is honestly incomplete because of data coverage. T100 does require
the previously noted historical Ticket 17 evidence to be rerun before reuse.

### Capacity mismatch and regeneration

The earlier Search refusal was caused by stale Ticket 79 raw measurements for
Windows build `10.0.26200`, while this workstation reports build
`10.0.26300`. A Ticket 92 rerun alone could not update that identity, and no
identity metadata was edited by hand. The raw Ticket 79 qualification was
remeasured, then Ticket 92 was regenerated through its existing production
qualification path. The current report records workstation identity
`sha256:9139b69176fd9203bf2e25aa3f2ca1c328694740621dbf105a988fe3c65724aa`,
capacity implementation identity
`sha256:f46242ac0eafea8a274a7438e0d1284184dfe2fdbef4cb7ad9d6826707d02fda`,
dependency identity
`sha256:6de9f27afd4830b1cc03ce9a3072db00b5b17df1e86fccd88c5e6f57fff534b5`,
and source revision `86d9191c897954c2dcb2d5574ed95df44752c973`. The working tree
was recorded dirty; the capacity-scope identity is measured from the exact
declared sources and lockfiles.

Ticket 79 completed with its declared partial measurements and Ticket 92's
decision is **BOUNDED**. The production path admitted the two-trial Search
below. Full canonical 10,000-trial replay remains `UNQUALIFIED`; the measured
heartbeat target also remains missed and is handled by the existing bounded
admission policy. These limits were not relaxed.

### Existing archive and exact data blocker

The run reused the existing local archive at
`C:\Users\W4TV5V8\PROJECTS\Codex\backtester\gridlab-studio\.studio\production-archive`;
it was not downloaded or duplicated. The Ticket 17 producer requested the
development interval `[2020-07-01, 2024-07-01)` at its declared one-minute
source cadence, resampled by the existing backend contract. The five-symbol
panel needs four complete symbols. The pre-holdout archive index has complete
48-month ranges for BTCEUR, ETHEUR, and XRPEUR only: **3 of 5**, below the
required **4 of 5**.

I checked only exact pre-holdout official archive metadata. Binance monthly
`1m` objects for SOLEUR from 2020-07 through 2021-04 returned HTTP 404, and the
official daily `1m` S3 listing returned zero keys for those ten month prefixes.
ADAEUR monthly objects for 2020-07 through 2020-10 also returned HTTP 404, with
zero keys in each corresponding daily listing. ADAEUR monthly objects from
2020-11 through 2021-04 do exist, but they cannot fill its earlier four-month
gap. No candle files were downloaded. Binance documents its daily/monthly Spot
archive and companion checksum contract in the
[official public-data repository](https://github.com/binance/binance-public-data).

The archive therefore cannot yield a fourth complete member for this fixed
calendar window. No panel symbol, month, coverage gate, fold, or identity rule
was changed. The smallest next action is to supply an eligible, checksum-
verified data source under the existing canonical panel contract that covers
the missing months for a fourth canonical symbol. If such official history does
not exist, an owner-level decision must revise the upstream panel/window
contract before Ticket 59 can finish; this ticket will not fabricate candles
or change those requirements.

### Real candidate-bound execution

The real-backend browser scenario used an isolated project/database and the
existing production archive. It created and reopened the Research project,
bound the strict BTCEUR range, saved the immutable configuration, completed a
buy-and-hold benchmark, submitted the bounded Search, and received two actual
candidate result identities:

- Project: `d883d445-1ad4-4aa3-88bc-135c1100ddc0`
- Search job: `914299fb-ec44-4d28-be82-f692ed48f838`
- Candidate results:
  `research-result:sha256:e2c0c7e2d809d80b41ada0cf4c672b2d350ed7ffab28263f4351e0ffc09041a2`
  and
  `research-result:sha256:9ea1536374df34f927c6148bf463016762cf9cf9deddc0d0e271b2046159f1e7`.

Candidate 0 was bound to its exact Search result and execution identity. The
browser submitted durable Ticket 17 job
`e07a2212-9bb5-49f3-a984-51c74632f603`, reloaded the page, and reattached to
the same job ID with project/Search/result context intact. The actual producer
completed in approximately 7.9 minutes, but returned `computed=false`,
`provenance_kind=INCOMPLETE`, `freshness=current`, and
`gate_outcome=NOT_EVALUATED`. Its sealed audit listed `panel.symbol_results` as
unverified and reported the missing development calendar for the incomplete
panel symbols. The producer correctly refused to claim computed economics or
candidate gates. Candidate 1's producer run, actual computed-economics
sensitivity, exact artifact-cache reuse, rendered gate matrix, summary-cell
click-through, and Compare presentation were not reached.

Measured during that run: peak process working set was `6,905,131,008` bytes
(about `6,585 MiB`); the isolated SQLite file grew from `15,802,368` to
`15,953,920` bytes (`+151,552` bytes) over the sampled interval
03:40:03–03:47:08 workstation-local time. That is a sampled interval, not a
full-job storage delta. The incomplete artifact's own byte length and separate
materialization duration were not surfaced or recorded, so neither is claimed.

### Implementation and focused evidence

- Per-summary values now link to exact audit keys in
  `CandidateEvidenceSections.tsx`; the audit panel in
  `CandidateEvidenceAudit.tsx` presents artifact identity/path, upstream
  identities, evidence kind, provenance, dimensions/coverage, freshness,
  computation status, gates, and failure reasons while retaining project,
  Search, candidate, and result context. Focused Results tests exercise exact
  links for panel symbols, walk-forward summaries/folds, concentration, stress,
  invariants, regime cells, and adaptation states. Real-browser click-through
  remains blocked by the incomplete producer artifact.
- Cohesive Results renderers were extracted from `ResultsWorkspace.tsx`,
  addressing the reported Divergent Change smell without unrelated refactoring.
  The Standards review found only small non-blocking duplicated display helpers.
- The first live candidate request exposed a frontend route error: robustness
  submission used the `/evidence/robustness-job` path instead of the backend's
  sibling `/robustness-job` route. A red-first client test reproduced the 404;
  `client.ts` now constructs the sibling route and the focused test passes.
- The independent Standards review found no material standards defect. The
  independent Spec review confirmed the audit-navigation/context behavior in
  focused tests and source, but kept computed candidate evidence and the full
  browser acceptance blocked on the real producer/data path.

Focused verification completed:

- `pytest gridlab-studio/tests/test_ticket59_candidate_evidence.py -q` — **32 passed** after the comparison typing fix.
- Ticket 100/101/102/103 and Ticket 77 engine/integrity modules — passed.
- Candidate-evidence, Ticket 17 route, artifact, and selected Ticket 46 route
  batch — passed; two unrelated Ticket 46 cases were excluded because they
  reproduce on the integration base.
- Ticket 92 capacity qualification tests — **18 passed**.
- Research V2 `ResultsWorkspace` and client tests — **32 passed**; TypeScript
  typecheck passed.
- Real-backend Playwright — reached actual Search candidates, candidate binding,
  candidate-specific durable job submission, and reattachment, then failed the
  assertion requiring `computed=true` on the real incomplete artifact. This is
  a production-path blocked result, not a fixture pass.
- `tools/verify.py --profile research-integrity --workers 2` passed version and
  architecture checks but exited 1 in the static quality-baseline step, before
  the research-integrity pytest stage. The same static baseline check exits 1 on
  the integration-base snapshot. Comparison against base identified the new
  Ticket 59 comparison-loop mypy assignment finding, which was fixed by using a
  distinct `reference_key`; the other reported locations are pre-existing or
  line-shifted findings in unchanged base code. No new lint finding was
  introduced. `git diff --check` passes.

Previously compared unrelated baseline failures remain: two Ticket 46 tests,
one Ticket 57 persisted-payload identity test, four V2 Data/configuration browser
cases, one Classic GridLabPanel test, and Ticket 83's dirty-tree sensitivity.
Those failures were reproduced against the integration base and are not
Ticket 59 regressions. Existing Starlette/httpx, FastAPI lifespan, Pydantic
field-shadow, and NumPy timezone warnings remain.

### Acceptance status

| Criterion | Status | Exact evidence and evidence class | Remaining limitation |
| --- | --- | --- | --- |
| Compatible comparison groups and explicit exclusions | **PASS** | Backend route and Results component tests; synthetic/fixture-backed comparison records. Real two-candidate Search identities exist. | The browser did not reach rendered Compare after the producer returned incomplete evidence. |
| All evidence sections render from exact backend artifacts | **BLOCKED** | V2 Results tests use exact projected artifact records; the actual bound producer returned `computed=false` and unverified panel/regime sections. | No computed candidate artifact exists to validate full section rendering, exact gates, or live audit click-through. |
| Computed-empty, incomplete/unverified, fixture/development, stale, and failed states stay distinct | **PASS** | Focused backend projection and V2 UI regressions; real producer API returned current `INCOMPLETE` rather than computed or stale. | Real-browser presentation of the computed states was not reached. |
| Durable missing-evidence submission and reconnect preserve selected context | **PASS** | Production-path candidate job accepted, browser reload retained the result, and GET reattached to the same job ID and exact project/Search/result context. | The durable job sealed incomplete evidence; computed gates and reuse were not exercised. |
| Gate failures cannot be overridden or hidden by return | **PASS** | Backend non-compensating gate tests and source review; no browser override exists. | No complete candidate gate matrix was evaluated because provenance was incomplete. |
| Different configurations produce different computed evidence through the bound producer | **BLOCKED** | Existing producer sensitivity tests use synthetic fixture input and pass; actual Search produced two candidates but candidate 0 evidence was incomplete. | Candidate 1 was not run and no real computed economic difference was demonstrated. |
| Focused artifact/route/UI tests and full real-backend browser workflow | **BLOCKED** | Focused backend/producer/artifact/route/UI suites pass; real Playwright reached the candidate-specific durable producer and reattached. | Browser failed at the actual `computed=true` assertion before gate display, artifact reuse, audit navigation, and Compare. |

Ticket 59 stays **BLOCKED**. The branch is not merged or resolved. No Ticket 107
or online-runtime files were changed, no promotion holdout was exposed, and no
trading authority was granted. Do not start Ticket 60 until Ticket 59's data
prerequisite and every blocked acceptance criterion are satisfied.

## Answer — RESOLVED (2026-12-02)

**Ticket 59 acceptance is satisfied** and the change is merged into
`codex/regime-aware-research-studio-migration` at merge commit
`d5579ee8055b72ae05519ff1f11b59563d018315`. Feature commit
`4ec7db50cbfd10c21aede3a059433fe7c6d4c3ac` contains the implementation and
evidence. This Answer supersedes the earlier blocked state above while
preserving it as the historical record of the fixed-calendar attempt.

### Calendar, prerequisite integrity, and capacity

The operator authorized a calendar selected from verified archive availability.
The existing local production archive was reused in place. All five canonical
symbols qualify over the archive-derived source window
`[2021-07-01, 2026-07-01)`. The producer used only the 48-month development
window `[2021-07-01, 2025-07-01)`; the separate 12-month locked promotion
holdout `[2025-07-01, 2026-07-01)` remained `NOT_EVALUATED`, with values not
exposed. The actual Search range was `[2025-06-01, 2025-07-01)`. Training
windows, eight rolling three-month test folds, expanding sensitivity, the
five-symbol panel, four-of-five breadth, and all existing gates were preserved.
Calendar identity:
`sha256:dbabe81a68c71bfe851a29c70fd91ba3d00a33b893519880faa3bf65729144fe`.

The resolver now selects only from archive-metadata calendars that fit the
Search in development, cover the proposed symbol, and contain at least four
canonical members. Among qualifying calendars it prefers canonical breadth,
then the latest window. It reports per-symbol actionable coverage in the
existing readiness response, blocks before production snapshot loading when no
calendar qualifies, excludes a noncanonical proposal from four-of-five
counting, and prefers an eligible proposal window over a broader canonical-only
window. The new selector is covered by the noncanonical and eligible-window
regressions. The calendar policy and producer identity are versioned; policy is
`latest-maximum-canonical-breadth-analysis-calendar/v2`, producer
`gridlab/ticket-59/development-only-panel-robustness-job/v4`.

Tickets 100–103 are present in the integration ancestry and the current
candidate-bound run. Ticket 100's causal execution identity is used. Ticket 101
keeps production snapshots development-only; Ticket 102 binds gates to exact
execution identity; Ticket 103's holdout-consumption route was not invoked. No
unresolved defect in 100–103 invalidated the evidence.

Ticket 79's raw capacity measurements were regenerated on the current
workstation using `tools/benchmark_ticket79.py`, then passed through the
existing `tools/qualify_ticket92.py` production qualification path. The raw
report identity is
`sha256:7041084d99f163bd6989c91f2562bf71daa04f69792210c43a3270c0148fb167`;
its workstation, source revision, capacity-scope, and dependency identities
match the current host and qualification inputs (`sha256:9139b69176fd9203bf2e25aa3f2ca1c328694740621dbf105a988fe3c65724aa`,
`86d9191c897954c2dcb2d5574ed95df44752c973`,
`sha256:00416b18b712448be4f3dfbac90854d0384db92b194d8eeb35ddd5d7e6ddac9b`,
and `sha256:6de9f27afd4830b1cc03ce9a3072db00b5b17df1e86fccd88c5e6f57fff534b5`).
The 512-trial/90-day result is the three-sample raw measurement (median
627.676271 s against 900 s). Ticket 92 calls it “predecessor” because it is the
Ticket 79 report reused as input to the later bounded qualification, not
because it came from a prior workstation. Ticket 92 separately measured its
32-trial production-service probe at 4.519902 s and verified restart/cache
reuse executed zero trials and reused all 32 artifact bindings. Ticket 79's
capacity benchmark input is a deterministic synthetic fixture; the actual
Ticket 59 candidate evidence below is from the checksum-verified production
archive. Heartbeat latency was 731.331 ms against the 50 ms target, so remains
a known miss. Full 10,000-trial canonical replay remains **UNQUALIFIED**. No
identity metadata was replaced by hand, no Search admission was bypassed, and
no capacity limit was weakened.

The earlier fixed `[2020-07-01, 2024-07-01)` attempt had only three complete
canonical members and discovered that after approximately 7.9 minutes and
6.43 GiB. Metadata-only preflight now blocks that case before expensive loading
or replay. The accepted 2021–2026 calendar qualifies all five symbols, so its
actual computed producer naturally takes longer: 752 and 666 durable-job
seconds for the two candidates. That is full candidate evidence, not the old
incomplete path.

### Production-path evidence identities and outcomes

The fresh isolated browser run used Research project
`cca4ff78-b592-4289-b960-008c04763151`, Search job
`58f436ea-03e0-4054-8009-a2d836141e1f`, selection identity
`2dd4db84c82efc4c8ad51c918e9e98ad1a0e10190f5b675071ea057e93c30b2e`, and
strict range identity
`998547e5b713743866b9d33f6e15f621fbf4c35e11669384327d32bb5c6c07f2`.
It created/reopened the project, bound data, saved the immutable configuration,
executed the buy-and-hold benchmark, ran the admitted two-candidate Search,
bound exact candidates, submitted durable producer jobs, and retrieved both
computed artifacts.

| Candidate | `grid.levels` | Search result / configuration identity | Candidate-bound producer job | Immutable artifact | Gate result |
| --- | --- | --- | --- | --- | --- |
| 0 | 8 | `research-result:sha256:e34f5edc23ba32a41e84ec58675d75b735ee23a5a33a8764ee217ff28082fbd4` / `research-config/v1:sha256:e46e13a77f86b29a1ccf2a4d43865a0b0c1f8dc1bb0f72993df9f3c2c4217b13` | `cadb1db4-fc69-46c7-ae02-2cf42e01f4b9` (752 s) | `sha256:sha256:05d6c8cb5d3500241dec597dccb2359dbf630e0dc3be78594149de6b7290e377` | `FAILED`, computed negative evidence |
| 1 | 10 | `research-result:sha256:ca96e91995bf7bed3be639da8c59e4224e26e3ed651f71d883191246f3e3172c` / `research-config/v1:sha256:197721c245b210846641315b96e6ffe74f0543ed163ce9ec2786cbd675d087c4` | `92167c39-390d-4054-aa5b-a3f6a72cf2be` (666 s) | `sha256:sha256:799ff5366039d5f1d7751eee816b21c2e6b1317122316b96eb6ba2e3a2a30449` | `FAILED`, computed negative evidence |

The exact producer artifact identity format is `kind:algorithm:digest`. These
Ticket 17 artifacts use `kind=sha256` and `algorithm=sha256`, so the returned
`sha256:sha256:<digest>` values above are the exact stored/API identities.

Both artifacts are current and `computed=true`, contain all eight required
sections, list no unverified sections, and include five-symbol rolling and
expanding evidence. Their panel breadth gate correctly reports zero passing
symbols against four required; positive-regime-cell and sideways-aggregate
gates fail, and regime coverage is 8/9 despite complete calendar coverage. The
adverse-risk/stress and invariant checks were computed. Candidate 0's combined
stress flow result was `0`; candidate 1's was `0.013602384090943609`, with
combined stress drawdown `-0.005616213213290113`. The distinct computed values
come from the actual candidate-bound producer, not fixture data or hashes.

Both candidates share the five source identities: BTCEUR
`sha256:19a243a864b48c53bd1abee8b18cfb14fe329ca9f71c0ddc13904ed1b8b8ebe4`,
ETHEUR `sha256:ee628a7783e6026172553b8b5a617a35f8142a27466bbf63f65a53eb332b2cc1`,
SOLEUR `sha256:e11a305176484baf63e5a63661523902a0df77d9b533dced6fbd6e6ea21965b0`,
XRPEUR `sha256:2463e89ebd351cd0fa5ea60e5c3810d566fe4927ea5dde4ce6aacc9e36298e7f`,
and ADAEUR
`sha256:55633d25fd5fa15920f866cf3b8d5fac552775945c1265b70539d4df875e2747`.
No holdout dataset identity was exposed.

The browser reloaded after the first candidate submission and reattached to the
same durable job with project/Search/result context intact. Exact identity
reuse returned cache job `961d1771-743a-4ef8-b474-6ff5c1578e5c` and the same
artifact identity. The browser displayed backend-owned gates, loaded all five
Results sections, compared the two Search candidates with explicit exclusions
for unverified `paired_cycles` provenance, and navigated per-summary cells to
their exact upstream artifact records. No incomplete candidate was silently
aligned or ranked.

Measured during that full workflow: backend working-set peak
`6,920,276,920` bytes (6,600 MiB), sampled every 500 ms; candidate evidence
responses `1,176,020` and `1,176,173` bytes; artifact materialization 92 ms and
114 ms; the regimes partition response `37,099,611` bytes in 1,125 ms; isolated
SQLite growth `16,146,432` bytes from 307,200 to 16,453,632 bytes. Browser
submit-to-completion was 755.803 and 669.498 seconds; the full run took 25.1
minutes.

### Acceptance and verification

| Acceptance criterion | Status | Exact verification and evidence class | Limitation |
| --- | --- | --- | --- |
| Exact-compatible comparison and explicit exclusions | **PASS** | Backend comparison route/Results tests; real Search candidates were excluded in browser with exact `paired_cycles` reasons. Production-path exclusions; fixture-backed compatible-group tests. | These Search summaries are not ranked because their paired-cycle evidence is unverified. |
| Required Results sections use exact artifacts | **PASS** | Both real artifacts are computed/current; browser loaded Performance, Regimes & adaptation, Robustness, Evidence & audit, and Compare; buy-and-hold benchmark was executed and bound. Production-path plus real browser. | Gate failures remain visible; no promotion decision is implied. |
| Distinct computed, empty, incomplete, stale, development, and failed states | **PASS** | Focused backend/UI state tests and actual `COMPUTED` artifacts with an unobserved ninth cell and failed gates. Production-path plus fixture-backed regression cases. | The missing regime cell is computed-empty/unobserved; coverage gate remains failed. |
| Durable missing-evidence submission, reconnect, exact reuse | **PASS** | Real browser reloaded and reattached to job `cadb1db4-fc69-46c7-ae02-2cf42e01f4b9`; cache job `961d1771-743a-4ef8-b474-6ff5c1578e5c` reused the exact artifact. Production-path and cached reuse. | Cache reuse is identity-specific; changed producer/calendar identities require fresh evidence. |
| Per-summary-cell upstream artifact navigation and exact context | **PASS** | Results tests cover panel, walk-forward summaries/folds, regime cells, adaptation states, concentration, stress, and invariants; production browser clicked a regime cell and rolling-primary summary to exact artifact records. Fixture-backed component tests plus production-path click-through. | Audit navigation is research provenance; it grants no promotion authority. |
| Non-compensating backend gates | **PASS** | Both production candidate gate matrices returned `FAILED`; focused backend gate tests prove a superior return cannot offset a failed gate. Production-path and behavior tests. | Neither candidate passes economic gates. |
| Materially different configurations produce different computed evidence | **PASS** | Distinct real Search configuration/execution identities and candidate-bound stress values `0` vs `0.013602384090943609`. Production-path. | This demonstrates software sensitivity, not profitability or eligibility. |
| Artifact, route, producer, UI, typecheck, and real-backend browser verification | **PASS** | Final backend candidate/calendar suite, producer/artifact/route suites, Results/client/routing frontend suites, typecheck, and fresh browser scenario all pass; see verification record below. | Repository baseline quality failures listed below are pre-existing and outside Ticket 59. |

### Verification record

- `pytest gridlab-studio/tests/test_ticket59_candidate_evidence.py -q` —
  **38 passed** on the final selector, including both new external-proposal
  calendar regressions and readiness-before-loader coverage.
- `pytest gridlab/tests/test_ticket17_panel_robustness.py -q` — passed; producer
  economic sensitivity and gate behavior checks.
- `pytest gridlab-studio/tests/test_ticket88_research_artifacts.py gridlab-studio/tests/test_ticket92_capacity_qualification.py -q` —
  **26 passed**.
- Focused Ticket 46 producer/route/development-boundary/cache tests — **5
  passed**. The separate
  `test_ticket59_panel_identity_cannot_reuse_ticket46_full_window_cache` also
  passes after updating its expected producer identity to v4.
- The selected Ticket 46 cancellation/reconnect route test still fails when it
  tries to resolve the live `BTCEUR 1m 2026-11` official checksum, which is not
  present in the archive index. This live-month checksum failure reproduces on
  the integration base and is not a Ticket 59 regression; its isolated failure
  is retained rather than hidden.
- V2 `ResultsWorkspace`, client, and routing tests — **43 passed**; TypeScript
  `tsc --build --pretty false` — **passed**.
- Fresh real-backend Playwright run — **1 passed** in 25.1 minutes, including two
  full candidate producers and the browser UI workflow. Final-source reconnect
  against the same persisted project — **1 passed** in 41.2 seconds; it verified
  current calendar identity, current artifact freshness, durable reattachment,
  and exact cache reuse without recomputation. The 0 ms cache-job duration in
  that reconnect is not reported as producer execution time; original durable
  runs took 752 s and 666 s.
- `git diff --check` — passed. No Ticket 107 or online-runtime path changed.

Ticket 100–103 producer, holdout-boundary, execution-identity, and atomic
holdout tests were reviewed; no unresolved integrity defect invalidated these
artifacts. The research-integrity verification command exits at its static
quality-baseline step before pytest, and the same baseline errors reproduce on
integration base `3e3391339446d97437637f032818a73087d2a912`. The Ticket 59
comparison mypy finding was fixed. Remaining baseline failures reproduced on
the base are two Ticket 46 tests, Ticket 57 persisted-payload identity, four V2
Data/configuration browser cases, one Classic GridLabPanel test, and Ticket 83
dirty-tree sensitivity. Existing Starlette/httpx, FastAPI lifespan, Pydantic
field-shadow, NumPy timezone, and browser color-environment warnings remain.

Independent Spec review passed the current candidate-bound production workflow,
holdout isolation, exact identities, browser reconnect, computed sensitivity,
and navigation. Independent Standards review confirmed both calendar
readiness findings resolved. Feature commit
`4ec7db50cbfd10c21aede3a059433fe7c6d4c3ac` was merged into the integration
branch at `d5579ee8055b72ae05519ff1f11b59563d018315`. Ticket 60 remains blocked
by Ticket 58.
Ticket 107 and online-runtime functionality were not modified; no trading
authority was granted.
