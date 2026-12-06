# 147 — Stabilize Results evidence and recovery actions

Type: correctness / Studio workflow
Status: resolved
Label: ready-for-agent
Blocked by: 139, 140

## What to build

Refreshing retains last valid evidence; resumable/stale states offer supported actions; Ticket 16 status errors offer retry.

## Acceptance criteria

- [x] Refreshing retains last valid evidence; resumable/stale states offer supported actions; Ticket 16 status errors offer retry.
- [x] A refresh shows the last identity-matched evidence with a distinct refreshing state.
- [x] Resumable/stale robustness and Ticket 16 status failure expose supported recovery actions without fabricating evidence.
- [x] Add focused behavior or route tests for the changed seam and record exact results; do not infer economic qualification from fixture tests.

## Boundaries

Findings: F5 F6 F7. Read both validation reports and the repository context/ADRs before implementation. Work only this ticket in its own feature worktree from current main after blockers resolve. Production Search capacity remains fail-closed; diagnostic Ticket 136 is separate.

## Completion

The main agent reviews the diff and focused verification, records limitations and an evidence-backed Answer, then integrates according to repository policy. Use only the repository-approved author/committer identity.

## Answer

Implemented on `codex/ticket-147-results-recovery`, based on `main` at `51315d8`. Results now keeps identity-matched Ticket 17 evidence visible during refresh and submission, announces the refresh/update state only after matching evidence exists (the initial request remains “Loading”), offers Resume through the existing exact-candidate durable submit route for `RESUMABLE` jobs, and offers status refresh plus a route to Research when evidence is stale. A failed Ticket 16 status read remains an error and exposes a retry that rechecks the same candidate.

Verification: from `gridlab-studio/frontend-research-v2`, `pnpm exec vitest run src/components/ResultsWorkspace.test.tsx -t 'resumes the exact durable Ticket 17|keeps identity-matched evidence|labels the initial Ticket 17|keeps the previous evidence|offers stale-evidence refresh|retries Ticket 16 status' --reporter=dot` passed (6 tests), and `pnpm run typecheck` passed. The full `ResultsWorkspace.test.tsx` module reported 40 passed and 3 failed: `links each regime cell and adaptation state to its own audit record`, `separates computed-but-empty regime cells from uncomputed evidence`, and `does not call an empty regime cell computed when calendar coverage is incomplete`. These results use frontend fixtures and do not establish economic qualification. No Search job ran and the production capacity guard was not changed.
