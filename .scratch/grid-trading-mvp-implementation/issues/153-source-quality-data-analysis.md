# 153 — Report source quality and display Data analysis

Type: correctness / Studio workflow
Status: resolved
Label: ready-for-agent
Blocked by: 145

## What to build

Out-of-order quality is sourced or marked unmeasured; the UI presents useful analysis or requests only needed data.

## Acceptance criteria

- [x] Out-of-order quality is sourced or marked unmeasured; the UI presents useful analysis or requests only needed data.
- [x] Source-order quality is aggregated from applicable provenance or explicitly reported as unmeasured.
- [x] The Data view shows useful returned analysis or requests only displayed fields; late identity-mismatched results are ignored.
- [x] Add focused behavior or route tests for the changed seam and record exact results; do not infer economic qualification from fixture tests.

## Boundaries

Findings: B4 F22. Read both validation reports and the repository context/ADRs before implementation. Work only this ticket in its own feature worktree from current main after blockers resolve. Production Search capacity remains fail-closed; diagnostic Ticket 136 is separate.

## Completion

The main agent reviews the diff and focused verification, records limitations and an evidence-backed Answer, then integrates according to repository policy. Use only the repository-approved author/committer identity.

## Answer

Resolved on `codex/ticket-153-source-quality-data-analysis`.

`DatasetAnalysisService.analyze()` now sums source-order counts only when the loaded active, verified partitions have valid counts and their complete coverage scopes form a contiguous match for the requested interval. Partial scopes or missing counts return `null`. The response schema and both generated Studio contracts represent that nullability. The Data view renders backend descriptive price statistics and labels unavailable source ordering as “Not measured.” Existing generation and identity checks continue to ignore late responses for an earlier selection.

Focused verification:

- `python -m pytest gridlab-studio/tests/test_ticket153_source_quality.py -q` — 3 passed using synthetic partition metadata and candle rows.
- `pnpm exec vitest run src/components/DataWorkspace.test.tsx` — 18 passed.
- `pnpm exec tsc --noEmit --project tsconfig.app.json --pretty false` — passed for Research V2.
- `python -m ruff check --no-cache gridlab-studio/backend/studio_analysis.py gridlab-studio/backend/schemas.py gridlab-studio/tests/test_ticket153_source_quality.py` — passed.
- OpenAPI export, both TypeScript contract generations, and `git diff --check` — passed.

The synthetic tests establish interval-scoped provenance and explicit unmeasured behavior; they do not establish economic qualification or production Search capacity. No Search job was run.
