# 60 — Record candidate decisions and prepare handoff

## Ticket 118 calendar supersession

New candidate handoffs must bind to Ticket 118's versioned 44-month source
calendar (34 development months plus a 10-month reserved interval) and its
22-month initial training/four 3-month fold geometry. The research panel remains
five symbols with four qualifiers; the nine-symbol eligible source set does not
expand that panel. Historical handoffs remain unchanged and do not satisfy the
new identity contract.

**What to build:** Let the operator review the backend-ranked eligible survivors,
record why one exact symbol-specific candidate is selected, and prepare an
immutable qualification handoff while preserving all rejected alternatives,
gates, evidence, and authority boundaries.

**Blocked by:** 58 — Add the interactive grid and trade evidence explorer.

Tickets 58, 59, 112, and 113 are resolved and integrated. Ticket 58's
paired-cycle presentation and unavailable states are available to this slice.
Ticket 114 retains the separate historical holdout-exposure question.

Ticket 60 must resolve the complete authoritative Search trial ledger and
candidate set from one project, job, result, and Search family; a caller-supplied
subset must not reduce the alternative count used for selection diagnostics.
Resolve the full standalone Ticket 16 artifact and the sealed Ticket 17 panel
artifact for that exact candidate configuration, execution assumptions, and
development dataset. The nested Ticket 17 walk-forward projection references
the standalone artifact; it is not itself the full Ticket 16 artifact. Consume
backend methodology and economic gates separately. Frozen or selection-exposed
folds remain ineligible, and no locked holdout values may be read.

**Status:** resolved

## Frontend target (Research Studio V2)

Replace the Candidates placeholder in `frontend-research-v2` with the durable
decision and handoff workflow described here and in
`research-studio-v2-ui-contract.md`. Preserve the shared shell and exact project,
search-family, candidate, and evidence identities. Do not extend Classic
Candidate selection or imply qualification/operational authority.

## Current problem

Candidate selection exists as a separate development-only seam. The consolidated
workflow must connect it to the complete search family and evidence while making
clear that selection is not historical proof, package admission, qualification,
or permission to trade.

## Required behaviour

- Consume the exact search-family, candidate result, benchmark, walk-forward,
  panel/regime, adverse execution, invariant, and gate artifacts already attached
  to the project. Identity mismatches fail closed.
- Backend selection first rejects every hard-gate failure, then applies the
  declared deterministic lexicographic ranking and multiple-testing credibility
  policy. The browser renders but cannot recalculate or reorder the decision.
- Show eligible survivors, rejected candidates, exact rejection/gate reasons,
  practical-equivalence handling, plateau/stability evidence where available,
  and all fixed assumptions.
- The operator selects only among backend-eligible candidates and records a
  durable rationale. The resulting candidate selection record links the exact
  candidate, ranking policy, evidence identities, alternatives, user decision,
  and timestamps.
- Prepare an immutable handoff manifest suitable for the later qualification
  workflow. Preparation, sealing/verification/admission, and starting a runtime
  remain distinct actions and authorities.
- Development-only, unconsumed holdout, incomplete evidence, or failed gates
  visibly prevent qualification eligibility. No UI override exists.

## Acceptance criteria

- [x] Only candidates with matching, complete, backend-passed prerequisites are
  selectable.
- [x] The displayed order and eligibility exactly match backend ranking and hard
  gates, including multiple-testing failure behaviour.
- [x] The selection record retains the complete search family and rejected
  alternatives; choosing one candidate cannot erase losing trials.
- [x] Refresh restores the same immutable selection and rationale.
- [x] Handoff preparation produces a content-identified manifest but cannot start
  Production-Data Paper, Testnet, or live operation.
- [x] Identity mismatch, stale evidence, missing panel coverage, consumed/absent
  holdout, or failed invariant prevents handoff with exact reasons.
- [x] Backend decision/property tests, API contracts, frontend review tests, and
  a browser selection/refresh flow cover the slice.

## Non-goals

- Do not execute the locked promotion holdout unless a separately authorized
  ticket owns that lifecycle.
- Do not admit a package or start qualification.
- Do not add manual gate overrides or a weighted composite score.

## Verification and handoff

Test hard-gate-before-ranking properties, identity mismatch, immutable rationale,
and authority separation. The Answer must state whether the produced record is
development-only, holdout-evaluated, or qualification-admissible; never imply a
higher status than the evidence proves.

The primary agent owns ranking/gate semantics, immutable decision identity,
authority separation, integration, review, and final acceptance. It may use
GPT-5.4 mini or another cheaper capable worker for bounded review UI or focused
tests, but must review the complete diff and personally verify every acceptance
criterion.

## Required branch, commit, merge, and next ticket

- Integration base: `codex/regime-aware-research-studio-migration`, with Tickets 58 and 59 merged
- Feature branch: `codex/ticket-60-candidate-handoff`
- Required commit message: `feat(studio): record candidate decision handoff`

```powershell
git switch codex/regime-aware-research-studio-migration
git status --short
git switch -c codex/ticket-60-candidate-handoff
```

After implementation and focused verification, resolve this ticket with its
evidence-backed `Answer`, stage only ticket-owned files, create the required
commit, and confirm a clean feature branch. The integrator then runs:

```powershell
git switch codex/regime-aware-research-studio-migration
git merge --no-ff codex/ticket-60-candidate-handoff
git status --short
```

Report `COMPLETE` or `BLOCKED`, branch, commit SHA, integration status, tests,
warnings, and risks. If complete and merged, Ticket 61 is the next ticket.

## Progress (2026-12-03)

Status: **claimed, implementation incomplete, not integrated**. The isolated
feature branch has a V2 Candidates review surface that renders only
backend-supplied ordering, gates, eligibility, alternatives, and blockers. It
has project-scoped client commands for decision and handoff, plus insert-once
SQLite record storage in the existing Studio run store. These are preparation
seams; no route currently grants selection or handoff authority.

The current backend has no durable, project-bound lookup for the complete
standalone Ticket 16 artifact of an exact Search candidate. The existing
Ticket 18 endpoint accepts caller-supplied Ticket 16/17 dictionaries and
cannot serve as Ticket 60's authoritative source. The Ticket 17 panel's
nested walk-forward projection is not a substitute. Selection and handoff
remain unavailable until the backend resolves the full Search family,
standalone Ticket 16 artifact, and sealed Ticket 17 artifact under matching
identities and applies the hard gates and multiple-testing policy.

Focused checkpoint checks: immutable store tests 3 passed; V2 Candidates and
client tests 14 passed; V2 typecheck and Ruff passed. No route-level or browser
selection/refresh test has passed, and no acceptance criterion is claimed.

## Progress update (2026-12-03)

Status: **claimed, implementation incomplete, not integrated**. The feature
worktree now resolves the complete project-bound Search ledger, binds and
stores a full standalone Ticket 16 development artifact, checks the sealed
Ticket 17 binding, and exposes fail-closed review and decision routes. Ticket
16 has durable jobs, a shared heavy-capacity worker, restart recovery,
cancellation, an exact project/Search/selection/configuration/source identity
binding, and a development-only archive snapshot. A full-resolution daily
rolling return path and the versioned Newey–West DSR calculation have focused
tests. The handoff policy and API refuse absent or consumed holdout state.

Candidate selection remains unavailable because the Search job's own trial
ledger cannot prove complete cross-research performance-selection exposure;
its DSR probability is provisional only. Handoff remains unavailable because
there is no authoritative, historically clean, unconsumed locked-holdout
lifecycle projection for this project. Ticket 114 records the separate
historical-exposure concern and is `ready-for-human`; Ticket 60 must not
silently assume that range is unseen. No holdout values have been read.

Focused checks: one combined backend/engine run had only three outdated
blocker-text assertions failing after the DSR method changed; the affected
candidate-policy module then passed 7/7. Separately, daily/DSR tests passed
8/8, route/worker/DSR tests passed 12/12, and a real-engine daily observation
test passed 3/3 with its focused module. V2 typecheck and the three affected
V2 test files passed 30/30. Ruff and
`git diff --check` pass for the recent edits. A successful selection/refresh
browser flow and a prepared handoff manifest are not yet verifiable; no
acceptance box is checked.

## Progress update after Ticket 114 integration (2026-12-03)

Ticket 114 is committed as `49e441e` and merged into the research integration
branch and this worktree. Its exposure gate marks the nominal final twelve
months exposed and the separate Ticket 112 audit range unknown. This Ticket 60
worktree retains its separate uncommitted implementation. Candidate review now
labels Ticket 16 and Ticket 17 blockers distinctly and renders a passed backend
eligibility result when no blockers exist. The focused review-route regression
passed 1/1; Ruff and `git diff --check` passed.

Selection still fails closed because one Search ledger cannot prove the complete
cross-research set of performance-inspected configurations. Handoff still lacks
an authoritative project-bound unconsumed holdout lifecycle and a human-reviewed
source/calendar decision for genuinely unseen data. Neither a candidate
selection nor a handoff manifest has been produced, so this ticket remains
claimed and incomplete. The earlier paragraph describing Ticket 114 as
`ready-for-human` is superseded by this update.

## Progress update: performance-inspection inventory (2026-12-03)

Added an immutable, metadata-only cross-research inspection snapshot model.
It deduplicates recorded inspections by configuration identity, preserves
unknown legacy lineage, and cannot assert complete history through a caller
flag. The DSR diagnostic now counts the union of known inspection identities
and the complete current Search ledger, while remaining ineligible because no
backend resolver can attest the full historic scope. This is diagnostic
progress, not an accepted DSR probability or an eligible candidate.

The focused DSR and snapshot modules passed 12/12 tests; Ruff and
`git diff --check` passed. The earlier selection and handoff blockers remain.

A read-only spec review identified that the Candidates view labelled absent
or incomplete evidence as a failed gate. The route now renders these as
`unavailable`; its focused API regression passed 1/1, with Ruff and
`git diff --check` passing. Full structured Ticket 16/17 gate presentation
remains part of the unfinished selection workflow.

## Planned holdout calendar (2026-12-03)

The operator delegated the twelve-month calendar choice. The metadata-only
investigation in `analysis-reports/ticket60-alternative-holdout-source-investigation.md`
found no demonstrably untouched valid historical alternative. The planned
source is official Binance Spot for the eventual exact symbol, with the future
half-open UTC holdout `[2027-01-01, 2028-01-01)` and preceding 48 development
months `[2023-01-01, 2027-01-01)`. This is a source/calendar reservation,
not an `UNSEEN` classification, a sealed dataset, a holdout evaluation, or
qualification. The existing exposure and preparation gates remain closed.

## Progress update: partial metadata authorities (2026-12-04)

The continuation branch resolves known project Search inspections from the
durable Search summaries and includes their distinct configurations in the
diagnostic count. Missing lineage, duplicate identities, incomplete jobs and
unenumerated non-Search or legacy history remain explicitly unknown; this
inventory cannot establish complete selection exposure or pass DSR.

The Ticket 103 store now offers an atomic metadata-only read of its active
exposure snapshot and family consumption. A project-bound advisory projection
reports consumed or unknown, never unseen or available. Studio has no configured
authoritative Ticket 103 store binding, and the current Ticket 16 artifact does
not establish the required source lineage and holdout quality. The handoff route
remains fail-closed and does not use this advisory projection as authority.

Focused verification: 26 backend policy, inspection inventory and holdout
lifecycle tests passed; the candidate review API test passed; three V2 component
tests passed, including a mock-backed decision remount. These checks do not prove
a real eligible selection, complete historical exposure or an available holdout.
Ticket 60 remains claimed, incomplete and not integrated; no acceptance box is
closed by this checkpoint. The earlier 2027–2028 reservation is superseded for
the current campaign by the Ticket 118 calendar described above; its reserved
2026 interval remains historically exposed under Ticket 114.

## Progress update: Ticket 118 integration (2026-12-04)

The continuation incorporates the research integration branch through Ticket
118. Candidate review now requires its exact source and development boundaries;
the DSR reader requires the versioned v2 geometry, four complete contiguous
three-month daily paths, and rejects stale 48/12 evidence. The DSR method has a
new v2 identity. Ticket 16 producer tests use the current campaign calendar and
continue to prove that only development records are supplied.

Focused verification: 63 candidate, producer, binding, inspection, holdout and
Ticket 114 gate tests passed. The candidate review API test also passed. Calendar
policy controls in the candidate test mock unrelated hard gates; they do not prove
a real eligible candidate. Ticket 117 and Ticket 108 remain separate online
runtime work. The Ticket 114 historical exposure finding and incomplete
inspection history continue to block eligible selection or unseen holdout
claims. Ticket 60 remains incomplete and is not integrated into the research
branch.

## Answer (2026-12-04)

Resolved as a software workflow. This Answer supersedes the earlier incomplete
progress checkpoints; it does not supersede their historical exposure findings.

Candidates now resolves the complete Search family and exact standalone Ticket
16, sealed Ticket 17, benchmark and gate evidence. Hard gates precede ranking;
execution-derived metrics, anchored practical-equivalence groups and the
versioned DSR calculation are rendered from backend results. Every rejected
alternative and the reviewed inspection snapshot remain bound to the immutable
selection and rationale.

The existing Studio SQLite boundary owns an append-only inspection registry.
Its metadata-only CLI enumerates durable research sources, requires an explicit
review of unresolved and manual history, rejects shrinking or replacing known
history, and invalidates stale coverage. It cannot manufacture production
inspection completeness through a browser flag.

Handoff uses the configured canonical Ticket 103 authority, exact checksum-bound
source metadata and exposure/consumption state. It holds the authority writer
lock and revalidates evidence inside the Studio persistence transaction.
Refresh, retries and record-integrity checks preserve the same content-identified
selection and manifest. Generic project updates cannot grant decision authority.

Final Ticket 60 regression: **141 passed**. The isolated positive browser flow
passed **2/2** against real policy, routes, registry and SQLite persistence, with
explicitly synthetic upstream evidence. Both affected existing project browser
contracts passed individually. The wider verification limitations and exact
changed-file inventory are recorded in
[the completion verification report](../../../analysis-reports/ticket60-completion-verification.md).
The full repository gate is **not** claimed as passed.

The produced acceptance-test handoff is **DEVELOPMENT_ONLY**, preparation-only,
and has no runtime authority. No real candidate was qualified, no locked holdout
was evaluated and no package was admitted. Ticket 118's current reserved interval
remains exposed under Ticket 114. Real missing inventory reviews, evidence or
failed gates continue to prevent selection or preparation as appropriate.

Closing branch: `codex/ticket-60-candidate-handoff-continuation`, containing the
original Ticket 60 feature history and the current research integration through
Ticket 117. Integrate it into `codex/regime-aware-research-studio-migration`;
the next ticket is **61 — Prove parity and retire replaced Research routes**.
Main cutover, legacy removal and worktree cleanup remain outside Ticket 60.
