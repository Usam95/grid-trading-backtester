# 145 — Keep Data workspace responses tied to selection

Type: correctness / Studio workflow
Status: resolved
Label: ready-for-agent
Blocked by: 141

## What to build

Late responses cannot switch symbol or analysis; role selection survives refresh; transient errors keep last-good progress and cancel controls.

## Acceptance criteria

- [x] Late responses cannot switch symbol or analysis; role selection survives refresh; transient errors keep last-good progress and cancel controls.
- [x] Out-of-order workspace and analysis responses are ignored using project, symbol, range, and request generation.
- [x] Descriptive role and last-good acquisition progress remain visible during a transient refresh failure.
- [x] Add focused behavior or route tests for the changed seam and record exact results; do not infer economic qualification from fixture tests.

## Boundaries

Findings: F2 F3 F11 F18. Read both validation reports and the repository context/ADRs before implementation. Work only this ticket in its own feature worktree from current main after blockers resolve. Production Search capacity remains fail-closed; diagnostic Ticket 136 is separate.

## Completion

The main agent reviews the diff and focused verification, records limitations and an evidence-backed Answer, then integrates according to repository policy. Use only the repository-approved author/committer identity.

## Answer

Data workspace requests are now bound to the project, selected symbol, and latest request generation. Responses from an earlier project or symbol are ignored, and mismatched project/symbol responses do not replace the current workspace. The persisted strict-replay role initializes the view once per project; subsequent refreshes preserve the operator's active role. Analysis requests and responses are checked against the current project, symbol, dataset, selected range identity, dates, and generation; returned dataset/range identities must match the request. A transient refresh failure keeps the last good workspace visible with an alert, including acquisition progress and cancellation controls. Data from a previous project stays hidden while the new project's workspace loads.

Evidence:

- `pnpm exec vitest run src/components/DataWorkspace.test.tsx` in `gridlab-studio/frontend-research-v2` — 17 passed. The component tests cover older symbol and project responses, role persistence across refresh, a late analysis response after range change, mismatched returned dataset/range identities, and retained acquisition progress/cancel controls after refresh failure.
- `pnpm run typecheck` in `gridlab-studio/frontend-research-v2` — passed.
- `git diff --check` — passed.

The tests use a fake `ResearchDataPort` with synthetic workspace and analysis responses; they establish frontend request identity and recovery behavior, not dataset availability or economic qualification. No Search job was submitted and the production Search capacity guard was not changed.
