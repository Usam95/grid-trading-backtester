# 139 — Invalidate Results catalogue on content changes

Type: correctness / Studio workflow
Status: resolved
Label: ready-for-agent
Blocked by: None

## What to build

Project-scoped lifecycle and benchmark changes that affect the catalogue invalidate it; heartbeat-only and other-project changes do not.

## Acceptance criteria

- [x] Project-scoped lifecycle and benchmark changes that affect the catalogue invalidate it; heartbeat-only and other-project changes do not.
- [x] Search cancellation, resumable, completed-trial, and finalization changes invalidate only the relevant project catalogue.
- [x] Heartbeat-only writes do not rebuild the catalogue; benchmark rows from another project do not alter its token.
- [x] Add focused behavior or route tests for the changed seam and record exact results; do not infer economic qualification from fixture tests.

## Boundaries

Findings: X3 P10. Read both validation reports and the repository context/ADRs before implementation. Work only this ticket in its own feature worktree from current main after blockers resolve. Production Search capacity remains fail-closed; diagnostic Ticket 136 is separate.

## Completion

The main agent reviews the diff and focused verification, records limitations and an evidence-backed Answer, then integrates according to repository policy. Use only the repository-approved author/committer identity.

## Answer

`research_results_catalogue_token` now reads Search status, phase, completion time, trial counters, cancellation state, winner eligibility, and errors from the compact lifecycle table, scoped to the requested project. It excludes heartbeat fields (`updated_at`, progress, last activity, and checkpoint) and backfills compatibility lifecycle rows before reading. Benchmark rows are filtered by their request's project ID and contribute status, phase, start/completion time, error, and immutable artifact ID. Other projects and heartbeat-only writes therefore leave the selected project's token unchanged.

Focused verification passed:

- `python -m pytest gridlab-studio/tests/test_ticket57_results_workspace.py -q -o addopts=''` — 13 passed.
- `python -m pytest gridlab-studio/tests/test_ticket68_research_progress.py -q -o addopts='' -k search_status_api_omits_immutable_trial_evidence` — 1 passed, 6 deselected.
- `python -m ruff check gridlab-studio/backend/studio_runs.py gridlab-studio/tests/test_ticket57_results_workspace.py gridlab-studio/tests/test_ticket68_research_progress.py` — passed.
- `git diff --check` — clean.

The focused route and store tests use seeded fixture jobs to verify cache behavior; they do not establish economic qualification. Test output included existing Starlette, Pydantic, and FastAPI deprecation/schema warnings. `ruff format --check` still reports existing formatting drift elsewhere in the touched modules; no broad reformat was applied. No Search job was submitted and the production Search capacity guard was not changed.
