# 80 — Close staged-search evidence integrity gaps

**Type:** implementation / research-integrity

**What to build:** Make staged research search fail closed when evidence is
missing, make finalist replay a real canonical execution stage, and bind the
published result summaries and capacity declarations to the evidence that they
claim to represent. An operator must never be shown a ranking-eligible trial,
finalist, or portable capacity estimate merely because a result is marked
completed.

**Blocked by:** 78 — Stage deterministic parameter search; 79 — Qualify
multi-year research capacity. Both blockers are resolved; this ticket repairs
the remaining integrity gaps found in their review.

**Status:** resolved

## Why this ticket exists

The current staged-search implementation can treat a computed result with no
explicit hard-gate decision as eligible. The finalist stage can relabel
already-executed development trials without performing a distinct finalist
replay. Staged artifact summaries are not fully checked against their section
payloads, and capacity calibration accepts reports with weak revision,
cleanliness, or required-limit evidence.

## Required behaviour

- Hard-gate evaluation is fail-closed. A trial is ranking-eligible only when it
  has an explicit passing hard-gate result, computed provenance, no unverified
  sections, and an executed or verified-reused state. Missing or
  `NOT_EVALUATED` gates are not success.
- The `FINALIST_REPLAY` stage performs a real canonical evidence execution for
  selected finalists. It must preserve the earlier discovery/refinement
  outcomes and must replay only the selected finalists, not the whole family.
- Finalist evidence has a distinct, auditable stage/fidelity identity and is
  not produced by changing labels on an earlier trial alone.
- Artifact publication verifies that compact summaries, configuration
  identity, result identity, manifest identity, and section bytes describe the
  same canonical result. A summary/section mismatch rejects publication or
  reuse.
- Capacity calibration fails closed unless the report has the required
  workload records, completion state, source/dependency identity, and clean
  qualification provenance. Dirty, incomplete, or weakly matched reports are
  explicitly `UNQUALIFIED` or `PARTIALLY_QUALIFIED`, never silently portable.
- Earlier-stage outcomes remain immutable and auditable, including rejected,
  failed, duplicate, cancelled, executed, and reused trials. Holdout/future
  data remains sealed.

## Acceptance criteria

- [x] A completed computed trial with missing, `NOT_EVALUATED`, or malformed
      hard-gate evidence is excluded from ranking and winner eligibility.
- [x] Explicit hard-gate pass/fail cases rank and reject deterministically,
      including unverified provenance and reused-artifact cases.
- [x] A staged integration run proves that finalist replay invokes the
      canonical executor exactly for the selected finalist set and does not
      re-execute the broad family.
- [x] Finalists retain complete canonical evidence with a distinct replay
      identity, while prior trial outcomes remain inspectable and unchanged.
- [x] Corrupt or inconsistent artifact summaries, manifests, identities, and
      section payloads are rejected before ranking or reuse.
- [x] Capacity reports with missing required limits, dirty provenance, stale
      source identity, or inconsistent status are rejected or downgraded
      explicitly.
- [x] Focused regression tests cover all preceding cases and confirm that
      holdout/future fields cannot influence ranking or finalist selection.

## Verification and execution budget

- Run the affected backend unit tests and artifact/capacity contract tests.
- Run one small staged integration family, for example 7–32 trials with at
  least two finalists, using a spy or deterministic executor to prove the
  finalist call count and evidence stage.
- Do not run a 1,000-, 10,000-, or multi-year canonical family as routine
  regression verification. Existing immutable artifacts may be reused when
  their identities remain valid.
- A full 10,000-trial canonical replay is not an acceptance requirement for
  this ticket. If separately requested, it must be reported as a qualification
  run rather than a normal test.

## Non-goals

- Do not change grid economics, accounting, safety states, holdout policy, or
  real-funds authority.
- Do not redesign the search algorithm or broaden the candidate domain.
- Do not rerun every historical Ticket 69–79 test merely because this ticket
  touches shared research contracts.

## Agent handoff

- Feature branch: `codex/ticket-80-research-evidence-integrity`
- Required commit message: `fix(research): close staged-search evidence integrity gaps`
- The agent must report the exact focused tests, finalist executor call count,
  capacity-report rejection cases, commit SHA, merge state, and any remaining
  unqualified capacity claims.

## Answer

Implemented and verified on the feature branch.

- Hard-gate ranking now requires explicit success, computed provenance, no
  unverified sections, and executed or verified-reused state; missing and
  malformed decisions fail closed.
- `FINALIST_REPLAY` now appends distinct finalist trials, executes only those
  trials through the canonical evidence path, and preserves discovery and
  refinement ledger outcomes. The focused integration family used 7 discovery
  trials, 2 refinement trials, and 2 finalist replays; the executor was called
  9 times and finalist evidence carried two distinct replay identities.
- Artifact publication, staged handoff, lazy reads, and reuse now verify
  section bytes, manifests, summaries, result/configuration identities, data
  identities, and finalist stage identity as one envelope.
- Capacity loading now rejects incomplete, dirty, stale, weakly matched, and
  inconsistent reports while retaining valid `PARTIALLY_QUALIFIED` and
  `UNQUALIFIED` states. The checked-in historical report remains unqualified
  until a fresh clean qualification records the current source and dependency
  identities.

Focused verification passed for the Ticket 80 integrity tests, Ticket 73
artifact contracts, Ticket 76 worker staging, Ticket 78 staged search,
Ticket 79 capacity contracts, and adjacent search-plan/result/lifecycle
regressions. No full 10,000-trial canonical replay was run.
