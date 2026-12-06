# 152 — Return safe actionable research API errors

Type: correctness / Studio workflow
Status: resolved
Label: ready-for-agent
Blocked by: None

## What to build

Selected research errors expose stable codes and retry guidance while internal exception detail remains in diagnostics.

## Acceptance criteria

- [x] Selected research errors expose stable codes and retry guidance while internal exception detail remains in diagnostics.
- [x] Representative stale, validation, integrity, and retryable failures return stable safe codes and actionable messages.
- [x] Raw exception text remains in internal diagnostics and is not exposed as route detail.
- [x] Add focused behavior or route tests for the changed seam and record exact results; do not infer economic qualification from fixture tests.

## Boundaries

Findings: X9. Read both validation reports and the repository context/ADRs before implementation. Work only this ticket in its own feature worktree from current main after blockers resolve. Production Search capacity remains fail-closed; diagnostic Ticket 136 is separate.

## Completion

The main agent reviews the diff and focused verification, records limitations and an evidence-backed Answer, then integrates according to repository policy. Use only the repository-approved author/committer identity.

## Answer

Added a stable Research API error catalogue with safe codes, retryability and recovery guidance. Search job/trial responses and durable job summaries now redact persisted exception text from operator-facing projections while retaining raw diagnostics in the store and backend logs. Selected project, Search, result, integrity, and range errors now use typed safe details; Research V2 displays guidance. Updated both committed OpenAPI documents and generated TypeScript contracts.

Verification:
- `python -m pytest gridlab-studio/tests/test_ticket152_safe_research_api_errors.py -q` — 7 passed, including a regression check that internal Search materialization preserves stored diagnostics while public materialization redacts them. The command required an elevated run because FastAPI TestClient's local asyncio socketpair stalled in the sandbox.
- `pnpm exec vitest run src/research/client.test.ts -t 'surfaces safe retry guidance'` — 1 passed.
- `pnpm exec tsc --noEmit --project tsconfig.app.json --pretty false` — passed in both `frontend-research-v2` and `frontend-typed` after contract regeneration.
- `python -m ruff check --no-cache` on the eight changed Python files — passed.
- `python tools/export_studio_openapi.py` with the Ticket 152 worktree first on `PYTHONPATH`, `pnpm run contracts:generate` in both frontends, and `git diff --check` — passed.
- The full `src/research/client.test.ts` run reported 17 passed and 1 failed: an unchanged legacy assertion expects the removed “Ticket 60 integration branch” message. The focused new client test passed.

These are API-contract and redaction checks; they do not qualify research economics, Search capacity, or trading authority.
