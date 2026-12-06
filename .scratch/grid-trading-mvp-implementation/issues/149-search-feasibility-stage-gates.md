# 149 — Explain Search feasibility and enforce stage gates

Type: correctness / Studio workflow
Status: resolved
Label: ready-for-agent
Blocked by: 137

## What to build

Preview distinguishes exploratory and finalist-reachable plans; deep links respect prerequisites; execution feedback distinguishes start from refresh failure.

## Acceptance criteria

- [x] Preview distinguishes exploratory and finalist-reachable plans; deep links respect prerequisites; execution feedback distinguishes start from refresh failure.
- [x] The backend preview states whether the requested plan can reach finalist evidence, and selected-configuration runs are labeled exploratory.
- [x] URL stage selection follows the same prerequisite checks as button navigation; cancellation cannot be submitted twice.
- [x] Add focused behavior or route tests for the changed seam and record exact results; do not infer economic qualification from fixture tests.

## Boundaries

Findings: X5 F13 F16. Read both validation reports and the repository context/ADRs before implementation. Work only this ticket in its own feature worktree from current main after blockers resolve. Production Search capacity remains fail-closed; diagnostic Ticket 136 is separate.

## Completion

The main agent reviews the diff and focused verification, records limitations and an evidence-backed Answer, then integrates according to repository policy. Use only the repository-approved author/committer identity.

## Answer

Implemented in `codex/ticket-149-search-feasibility`, based on main tip
`7fb1c21d4ef0ee658a766680b0f599fde5a180d4`.

- Backend previews report `evidence_scope`, structural finalist-stage reachability,
  and reasons when a plan cannot reach that stage. Reachability requires a valid,
  capacity-admitted plan with stage allocations and a complete qualifying
  neighborhood budget; selected-configuration execution is always exploratory.
- Research Studio uses one prerequisite resolver for button navigation, URL
  stage context, and benchmark continuation. Search cancellation is guarded
  while in flight and while the backend reports `CANCELLING`.
- Search-start errors remain separate from project-refresh errors after the
  backend returns a job. Polling errors clear after a successful refresh.
- Finalist reachability describes structural possibility only. The preview and
  UI state that development hard gates and complete-neighborhood plateau checks
  still have to pass. No economic qualification is inferred from fixtures.
- Search capacity admission was not changed or bypassed. The positive planner
  test locally stubs the capacity decision to isolate stage reachability; it
  does not measure capacity or authorize production Search.

Verification on the isolated feature worktree:

- `pytest gridlab-studio/tests/test_ticket78_staged_search.py -q -k
  'preview_marks_selected_configuration_as_exploratory_only or
  small_parameter_search_preview_is_exploratory_without_refinement_budget or
  finalist_stage_reachability_requires_a_complete_qualifying_neighborhood or
  parameter_search_preview_reports_a_structurally_reachable_finalist_stage'`:
  **4 passed**.
- Research V2 Vitest focus for `ResearchExecution`, `ResearchWorkspace`, and
  routing: **3 files, 26 tests passed** (using a temporary resolver config,
  removed after the run).
- Research V2 and typed frontend typechecks: **passed**.
- Research V2 frontend build: **passed**.
- `git diff --check`: **passed**.

Read-only review found no documented standards breach and no definite spec
gap. The standards review noted only a low-priority judgment-call smell: the
reachability helper returns a `(bool, reasons)` tuple. The spec review noted
that reachability is conditional on future trial outcomes; this is surfaced as
structural possibility and is not a prediction that a gate or plateau will
pass.
