# 57 — Consolidate completed work in Results

**What to build:** Give the operator one backend-connected Results destination
that lists completed project work and opens a selected run or search candidate in
an understandable dashboard without losing provenance or recalculating evidence.

**Blocked by:** 56 — resolved; closure consistency cleanup complete.

**Status:** resolved

## Frontend target (Research Studio V2)

Replace the Results placeholder in `frontend-research-v2` with the project-scoped
catalogue and selected-result analysis workspace described here and in
`research-studio-v2-ui-contract.md`. Preserve the shared shell and deep-link
identity. Do not extend the Classic Runs, Compare, or Evidence pages; they remain
available only during additive migration.

## Current problem

Completed Experiments records, Grid Lab results, adaptive research jobs,
comparisons, and evidence currently have separate locations and scopes. The new
workflow needs one project-filtered catalogue and one candidate-focused analysis
surface while preserving the true identity and job family of every record.

## Required behaviour

- List completed, failed, cancelled, interrupted, and running project jobs with
  type, lifecycle, timestamps, identity, progress/failure reason, and result link.
  Do not pretend all job families are interchangeable.
- Present a completed search with its declared family, fixed assumptions,
  benchmarks, evaluated/failed trial counts, data and configuration identities,
  and backend-produced candidate ordering or eligibility state.
- A selected candidate dashboard provides stable sections for Overview,
  Grid & trades, Performance, Regimes & adaptation, Robustness, Evidence & audit,
  and Compare. Sections may initially state that later-ticket evidence is not yet
  available, but must not fabricate it.
- Overview leads with net result while also showing drawdown, fees, completed
  paired-cycle evidence, terminal result, inventory/accounting context, hard-gate
  state, benchmark differences, and plain-language limitations.
- Filters and sorting operate on typed backend fields. Any ranking policy remains
  backend-owned and hard gates precede return comparison.
- Opening a copied result URL restores the exact project, search, run/candidate,
  and artifact identities. Missing/stale artifacts fail visibly.

## Acceptance criteria

- [x] One project Results page can find and open records from the migrated
  workflow after refresh, without relying on the latest browser-memory result.
- [x] Job types and terminal states remain accurate and their immutable inputs
  and provenance are inspectable.
- [x] The candidate dashboard renders backend metrics and gate states with no
  browser-side financial calculation or invented eligibility.
- [x] Benchmark comparisons are shown only when the backend declares them
  compatible.
- [x] Empty, partial, failed, cancelled, and stale states explain what happened
  and what can safely be done next.
- [x] Contract tests, result-view model tests, affected frontend tests, and browser
  deep-link/refresh tests cover the slice.

## Non-goals

- Do not implement the detailed interactive chart, robustness composition, or
  candidate handoff; their sections may be honest placeholders until Tickets
  58–60.
- Do not merge unrelated P&L across symbols or experiment identities.
- Do not replace immutable result records with a mutable project summary.

## Verification and handoff

Test the backend result catalogue against multiple job families and terminal
states, then verify frontend filtering, deep links, refresh, and failure states.
Record any current job family that cannot yet be associated with a project.

The primary agent owns result identity, metrics/gate authority, deep-link
semantics, integration, review, and final acceptance. It may use GPT-5.4 mini or
another cheaper capable worker for bounded catalogue/dashboard presentation or
focused tests, but must inspect the full diff and personally verify the complete
acceptance criteria.

## Required branch, commit, merge, and next ticket

- Integration base: `codex/regime-aware-research-studio-migration`, with Ticket 56 merged
- Feature branch: `codex/ticket-57-results-workspace`
- Required commit message: `feat(studio): consolidate research results workspace`

```powershell
git switch codex/regime-aware-research-studio-migration
git status --short
git switch -c codex/ticket-57-results-workspace
```

After implementation and focused verification, resolve this ticket with its
evidence-backed `Answer`, stage only ticket-owned files, create the required
commit, and confirm a clean feature branch. The integrator then runs:

```powershell
git switch codex/regime-aware-research-studio-migration
git merge --no-ff codex/ticket-57-results-workspace
git status --short
```

Report `COMPLETE` or `BLOCKED`, branch, commit SHA, integration status, tests,
warnings, and risks. If complete and merged, Tickets 58 and 59 are the next
frontier and may start in parallel on separate worktrees.

## Answer — 2026-08-30

COMPLETE. Implemented on `codex/ticket-57-results-workspace` with the required
commit message `feat(studio): consolidate research results workspace`.

The Results placeholder is now connected to a backend-owned project catalogue
and immutable result routes. It lists supported search, selected-configuration,
and benchmark job families with lifecycle, timestamps, progress, identities,
provenance, failure/partial state, and exact result links. Search candidates
open through their own persisted result identity; the family card does not
invent a ranking or point at an arbitrary first candidate. The selected-result
dashboard renders backend metrics, hard-gate state, accounting context,
limitations, and compatible benchmark comparisons, while later-ticket
sections remain honest placeholders. Missing, mismatched, and stale identities
fail visibly and copied URLs restore the exact project/result context.

Verification:

- `gridlab-studio/tests/test_ticket57_results_workspace.py`: 10 passed.
- Research Studio V2 `pnpm run typecheck`: passed.
- Research Studio V2 `pnpm run test`: 11 files, 62 tests passed.
- Research Studio V2 `pnpm run build`: passed.
- `tests/browser/ticket-57-results.spec.ts`: 2 real-backend Playwright tests
  passed, including refresh and exact-identity failure coverage.
- Both V2 and Classic OpenAPI contracts were regenerated; Classic typecheck
  passed. The existing Classic suite had 96 passed and one unrelated
  `GridLabPanel` divergence-note failure.

Known warnings are existing FastAPI/Pydantic deprecations and the isolated
Classic test failure above. The full historical baseline gate was not run.
The feature branch is clean after this commit; integration into
`codex/regime-aware-research-studio-migration` remains pending. Tickets 58 and
59 remain the next work only after that merge and are not included here.
