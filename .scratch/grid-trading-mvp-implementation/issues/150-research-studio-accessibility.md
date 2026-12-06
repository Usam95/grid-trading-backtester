# 150 — Restore Research Studio landmarks and focus

Type: correctness / Studio workflow
Status: resolved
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

Research Studio V2 now exposes one page-level `<main>` landmark, one page heading, and a first-focusable “Skip to content” link that focuses the main region without changing the hash route. The Manage project dialog keeps focus through rerenders, contains Tab and Shift+Tab, closes on Escape, and restores its opener. The chart is a labelled keyboard-operable group with event controls exposed alongside the evidence table. Deep-linked audit records receive focus after their evidence arrives, including when that response is delayed.

Focused verification passed:

- `pnpm exec vitest run src/App.test.tsx -t 'keeps project administration subordinate'` — 1 passed.
- `pnpm exec vitest run src/components/GridTradeExplorer.test.tsx` — 13 passed.
- `pnpm exec vitest run src/components/ResultsWorkspace.test.tsx -t 'opens the exact upstream audit record'` — 1 passed.
- `pnpm exec vitest run src/components/ResultsWorkspace.test.tsx -t 'typed Ticket 58 explorer|never reuses a grid section'` — 2 passed.
- `pnpm run typecheck` and `pnpm run build` — passed.
- Browser checks for the project shell/dialog/skip link, Ticket 58 chart interactions, and delayed audit focus — 1 passed each.
- `git diff --check` — clean.

The focused Vitest runs used a temporary local resolver alias because Vite could not resolve the installed Testing Library package from the worktree setup file; the alias was removed and is not in the final diff. An earlier broader `pnpm exec vitest run src/App.test.tsx src/components/GridTradeExplorer.test.tsx src/components/ResultsWorkspace.test.tsx` run reported 50 passed and 16 failed, and was not rerun after the focused fixes. Full component suites therefore remain unverified. Browser audit evidence came from the seeded Ticket 57 fixture with a delayed mocked evidence response. No Search job was submitted, the capacity guard was not changed, and no screen-reader device session was run. These UI checks make no claim about economic qualification, profitability, or trading authority.

