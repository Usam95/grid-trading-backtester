# 141 — Bind reviewed Data identities and explain detached work

Type: correctness / Studio workflow
Status: resolved
Label: ready-for-agent
Blocked by: None

## What to build

The backend verifies the exact dataset and range identities reviewed in the UI; downstream detached references are confirmed and summarized.

## Acceptance criteria

- [x] The backend verifies the exact dataset and range identities reviewed in the UI; downstream detached references are confirmed and summarized.
- [x] The bind request echoes the dataset and range identities the operator saw; a changed archive/range yields a stale-selection response.
- [x] Before and after binding, the UI names downstream references that will be or were detached while immutable records remain available.
- [x] Add focused behavior or route tests for the changed seam and record exact results; do not infer economic qualification from fixture tests.

## Boundaries

Findings: X7 X10. Read both validation reports and the repository context/ADRs before implementation. Work only this ticket in its own feature worktree from current main after blockers resolve. Production Search capacity remains fail-closed; diagnostic Ticket 136 is separate.

## Completion

The main agent reviews the diff and focused verification, records limitations and an evidence-backed Answer, then integrates according to repository policy. Use only the repository-approved author/committer identity.

## Answer

The Data workspace now resolves a strict selection into a review step that shows the exact dataset identity, range identity, UTC date range, and any dependent draft references that will be detached. The final bind echoes those reviewed identities and the captured project revision. Project changes during review are rejected before binding; archive or range identity changes are rejected by the backend without mutating the project or creating a selection. The current backend contract reports identity mismatches as HTTP 400. After a successful bind, the UI reports the backend's exact `staled_dependencies`; immutable records remain available. Review controls stay locked while the bind request is in flight.

Evidence:

- `python -m pytest gridlab-studio/tests/test_ticket53_data_project_binding.py -q -k 'identity_mismatch_bind_is_refused or rebind_stales_dependent_drafts_but_preserves_completed_results'` — 3 passed. The parameterized route case covers both dataset and range identity mismatches and verifies no project revision/reference mutation or selection record; the rebind case verifies stale drafts and preserved immutable results.
- `ruff check gridlab-studio/tests/test_ticket53_data_project_binding.py` — passed.
- `pnpm exec vitest run src/components/DataWorkspace.test.tsx` — 11 passed.
- `pnpm run typecheck` and `pnpm run build` in `gridlab-studio/frontend-research-v2` — passed.
- `pnpm exec playwright test tests/browser/research-v2-shell.spec.ts -g 'binds a backend-admitted data range explicitly and preserves it after refresh'` — 1 passed against the local Studio backend; the browser test verifies the identities shown in review match the bind request body.
- `git diff --check` — passed.

The route tests use a temporary SQLite store and admitted archive fixture; the browser test uses an existing verified range. These checks prove binding and UI behavior only, not economic qualification. Test output included existing Starlette/httpx, Pydantic field-shadowing, and FastAPI lifespan deprecation warnings; Playwright also reported that `NO_COLOR` is ignored while `FORCE_COLOR` is set. No Search job was submitted and the production Search capacity guard was not changed.
