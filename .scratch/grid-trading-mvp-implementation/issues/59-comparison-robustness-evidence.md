# 59 — Integrate comparison, robustness, and audit evidence

**What to build:** Complete the selected candidate's Results analysis with
compatible comparisons, walk-forward and cross-symbol evidence, regime and
adaptation attribution, adverse execution/stress evidence, and an auditable gate
matrix composed from backend-owned artifacts.

**Blocked by:** 55 — Store and reuse identified benchmark results; 57 —
Consolidate completed work in Results; 82 — Bind reusable research evidence to
source and execution identity; 83 — Preserve search failures and project
admissibility consistently.

**Status:** ready-for-agent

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
  aligned or ranked.
- [ ] Walk-forward, panel, regime, adaptation, concentration, benchmark, stress,
  and invariant sections render from their exact backend artifacts.
- [ ] The UI visibly distinguishes computed-but-empty, incomplete/unverified,
  fixture/development, stale, and failed evidence.
- [ ] Required missing evidence can be submitted/reconnected as a durable job
  without losing the selected result context.
- [ ] Gate failures cannot be overridden or hidden by superior return.
- [ ] Materially different configurations still produce materially different
  evidence through the real producer path.
- [ ] Focused artifact/route tests, evidence composition tests, comparison UI
  tests, and real-backend browser coverage verify the slice.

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
