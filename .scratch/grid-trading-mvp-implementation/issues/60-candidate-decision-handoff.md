# 60 — Record candidate decisions and prepare handoff

**What to build:** Let the operator review the backend-ranked eligible survivors,
record why one exact symbol-specific candidate is selected, and prepare an
immutable qualification handoff while preserving all rejected alternatives,
gates, evidence, and authority boundaries.

**Blocked by:** 58 — Add the interactive grid and trade evidence explorer.

Tickets 59, 112, and 113 are resolved and integrated. Ticket 58 remains a
separate dependency for paired-cycle presentation and unavailable states.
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

**Status:** claimed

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

- [ ] Only candidates with matching, complete, backend-passed prerequisites are
  selectable.
- [ ] The displayed order and eligibility exactly match backend ranking and hard
  gates, including multiple-testing failure behaviour.
- [ ] The selection record retains the complete search family and rejected
  alternatives; choosing one candidate cannot erase losing trials.
- [ ] Refresh restores the same immutable selection and rationale.
- [ ] Handoff preparation produces a content-identified manifest but cannot start
  Production-Data Paper, Testnet, or live operation.
- [ ] Identity mismatch, stale evidence, missing panel coverage, consumed/absent
  holdout, or failed invariant prevents handoff with exact reasons.
- [ ] Backend decision/property tests, API contracts, frontend review tests, and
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
