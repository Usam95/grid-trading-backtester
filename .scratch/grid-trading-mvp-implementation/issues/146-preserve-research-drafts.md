# 146 — Preserve configuration and candidate drafts

Type: correctness / Studio workflow
Status: resolved
Label: ready-for-agent
Blocked by: 138

## What to build

A configuration server error cannot expose editable defaults; candidate conflict reloads revision while retaining the operator draft.

## Acceptance criteria

- [x] A configuration server error cannot expose editable defaults; candidate conflict reloads revision while retaining the operator draft.
- [x] A configuration 5xx after catalogue load leaves no writable default form; only a genuine not-found permits a new draft.
- [x] Candidate selection and rationale survive refresh and 409; a fresh revision is loaded before any deliberate retry.
- [x] Add focused behavior or route tests for the changed seam and record exact results; do not infer economic qualification from fixture tests.

## Boundaries

Findings: F4 F8. Read both validation reports and the repository context/ADRs before implementation. Work only this ticket in its own feature worktree from current main after blockers resolve. Production Search capacity remains fail-closed; diagnostic Ticket 136 is separate.

## Completion

The main agent reviews the diff and focused verification, records limitations and an evidence-backed Answer, then integrates according to repository policy. Use only the repository-approved author/committer identity.

## Answer

Configuration fields are exposed only after the backend catalogue and current configuration have loaded, or the configuration endpoint returns `not_found`. Other catalogue or configuration errors render an error panel with a refresh action and no writable form. Candidate selection and rationale now survive candidate-view refreshes. When recording a decision returns a stale project revision, the frontend reloads the candidate view while the submission remains busy, retains the draft, and enables a deliberate retry only against the newly loaded `project_revision`. Drafts clear when the workspace switches projects. Candidate eligibility and ranking remain backend-owned.

Evidence:

- `pnpm exec vitest run src/components/ResearchConfiguration.test.tsx src/components/CandidatesWorkspace.test.tsx` in `gridlab-studio/frontend-research-v2` — 13 passed.
- `pnpm run typecheck` in `gridlab-studio/frontend-research-v2` — passed.
- The four focused new regressions produced three expected failures before the fix and passed afterward.

The component tests use a synthetic port and a typed stale-revision error; they prove frontend recovery behavior, not backend candidate eligibility, economic qualification, or profitability. No Search job was submitted and the production Search capacity guard was not changed.
