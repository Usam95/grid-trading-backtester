# 148 — Keep navigation and job summaries current per project

Type: correctness / Studio workflow
Status: resolved
Label: ready-for-agent
Blocked by: 138, 139

## What to build

Navigation preserves Ticket 52 resume without revision churn; job and benchmark responses stay project-bound; Results availability is backend-derived.

## Acceptance criteria

- [x] Navigation preserves Ticket 52 resume without revision churn; job and benchmark responses stay project-bound; Results availability is backend-derived.
- [x] Workflow navigation preserves last meaningful resume state without incrementing the core project revision on every tab.
- [x] Header and benchmark responses from a prior project are ignored; Results availability comes from backend state.
- [x] Add focused behavior or route tests for the changed seam and record exact results; do not infer economic qualification from fixture tests.

## Boundaries

Findings: F1 F12 F15 F17 F19. Read both validation reports and the repository context/ADRs before implementation. Work only this ticket in its own feature worktree from current main after blockers resolve. Production Search capacity remains fail-closed; diagnostic Ticket 136 is separate.

## Completion

The main agent reviews the diff and focused verification, records limitations and an evidence-backed Answer, then integrates according to repository policy. Use only the repository-approved author/committer identity.

## Answer

Implemented and verified on the Ticket 148 feature branch. Workflow navigation now persists `resume_step` through a dedicated project-scoped endpoint without changing the project's revision or `updated_at`; revisioned project updates retain a cursor written after their initial snapshot. Results availability is read from the backend catalogue, and entering Results reloads that catalogue. Header and benchmark responses are checked against the active project, with family-specific lifecycle predicates centralized for each job type. Header polling permits one in-flight request per project generation so a slow response is not invalidated by the next timer tick.

Focused evidence:

- `pytest gridlab-studio/tests/test_ticket148_project_resume_step.py gridlab-studio/tests/test_ticket138_project_patch_cas.py -q` — 6 passed.
- Focused Research Studio Vitest run across `App`, `ProductHeader`, `ResearchBenchmarks`, `ProjectWorkspace`, client, and lifecycle modules — 48 passed.
- Research frontend typecheck and production build — passed.
- Real-backend browser workflow for project creation, navigation, refresh, and reopen — 1 passed using an isolated temporary database.
- OpenAPI and TypeScript contracts regenerated from the feature backend for both frontends; `git diff --check` passed.

The complete baseline gate and full browser suite were not run. No Search job was started and no capacity guard was changed. These route, unit, and browser checks establish workflow behavior only; they do not establish strategy qualification, profitability, or Paper/Testnet/live authority.
