# 151 — Render evidence precision and status faithfully

Type: correctness / Studio workflow
Status: resolved
Label: ready-for-agent
Blocked by: None

## What to build

Unknown differs from false only where allowed; backend display strings remain exact; stale/internal ticket copy is removed.

## Acceptance criteria

- [x] Unknown differs from false only where allowed; backend display strings remain exact; stale/internal ticket copy is removed.
- [x] Nullable evidence states distinguish not evaluated from failed only where the schema permits absence.
- [x] Exact backend decimal/display strings survive formatting; obsolete limitations and internal ticket labels disappear.
- [x] Add focused behavior or route tests for the changed seam and record exact results; do not infer economic qualification from fixture tests.

## Boundaries

Findings: F9 F10 F20 B5. Read both validation reports and the repository context/ADRs before implementation. Work only this ticket in its own feature worktree from current main after blockers resolve. Production Search capacity remains fail-closed; diagnostic Ticket 136 is separate.

## Completion

The main agent reviews the diff and focused verification, records limitations and an evidence-backed Answer, then integrates according to repository policy. Use only the repository-approved author/committer identity.

## Answer

Ticket 151 is implemented on codex/ticket-151-faithful-evidence-display. Results and candidate evidence now share display helpers: booleans remain distinct from nullable and unreported states, numeric JSON uses its unrounded string form, backend decimal strings pass through unchanged, and final promotion status is rendered exactly as returned. Results and candidate controls no longer expose internal Ticket 16/17 labels or stale future-ticket limitations. The result projection now points users to the existing candidate evidence panel for robustness details.

Focused verification:

- ResultsWorkspace and client Vitest selection: 12 passed, 52 filtered.
- pnpm exec tsc -b --pretty false: passed.
- python -m pytest gridlab-studio/tests/test_ticket57_results_workspace.py::test_selected_candidate_overview_preserves_fixture_metrics_and_gate_state -q: 1 passed; existing FastAPI/Starlette deprecation and schema-shadowing warnings.
- python -m ruff check gridlab-studio/backend/research_results.py gridlab-studio/tests/test_ticket57_results_workspace.py: passed.
- git diff --check: passed.
- Full ResultsWorkspace.test.tsx module: 44 passed, 3 failed in existing audit-link and regime-copy cases. The failures expect copy absent from the source at the branch base or exercise an unchanged audit-link mapping; they remain unresolved outside Ticket 151.

The new component tests use constructed evidence fixtures. They prove display behavior only; no Search job ran, no production capacity or economic qualification was performed, and no profitability or trading-authority claim is made. The fresh Search capacity guard remains untouched and fail-closed.
