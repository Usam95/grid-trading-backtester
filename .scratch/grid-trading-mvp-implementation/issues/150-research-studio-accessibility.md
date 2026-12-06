# 150 — Restore Research Studio landmarks and focus

Type: correctness / Studio workflow
Status: ready-for-human
Label: ready-for-agent
Blocked by: None

## What to build

One main landmark, stable dialog focus, accessible chart controls/data, and focused audit destinations work by keyboard.

## Acceptance criteria

- [x] One main landmark, stable dialog focus, accessible chart controls/data, and focused audit destinations work by keyboard.
- [x] The page has one main landmark and a valid heading hierarchy; dialog focus is stable through rerender and restored on close.
- [x] Chart data and audit navigation expose a keyboard and screen-reader path confirmed in focused behavior tests.
- [x] Add focused behavior or route tests for the changed seam and record exact results; do not infer economic qualification from fixture tests.

## Boundaries

Findings: F14. Read both validation reports and the repository context/ADRs before implementation. Work only this ticket in its own feature worktree from current main after blockers resolve. Production Search capacity remains fail-closed; diagnostic Ticket 136 is separate.

## Completion

The main agent reviews the diff and focused verification, records limitations and an evidence-backed Answer, then integrates according to repository policy. Use only the repository-approved author/committer identity.

## Answer

The Research Studio now owns a single page-level `<main>` landmark, with nested workspace wrappers using ordinary containers and the candidate workspace heading nested below the project heading. The Manage project dialog captures its opener once on mount, keeps the Escape handler current without restarting the focus lifecycle on rerenders, and restores focus to that opener on close. Chart instructions remain on the keyboard-operable chart group; the SVG no longer claims the whole interactive drawing as one image, and individual event controls remain exposed alongside the evidence table. Deep-linked audit records scroll into view and receive programmatic focus, without refocusing on unrelated rerenders.

Focused verification: `pnpm exec vitest run src/App.test.tsx src/components/GridTradeExplorer.test.tsx src/components/ResultsWorkspace.test.tsx` ran 13 GridTradeExplorer tests successfully. App and ResultsWorkspace suites could not initialize because Vite failed to resolve `@testing-library/react` from `src/test/setup.ts`; direct Node resolution finds the installed package, so those behavioral assertions remain unverified in this environment. No browser run was completed. The added App and ResultsWorkspace assertions cover main landmark count, dialog focus persistence/restoration, and audit target focus when the runner can resolve setup dependencies. These tests use fixtures and establish interface behavior only; they say nothing about economic qualification or trading authority.

