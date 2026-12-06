# 140 — Make Ticket 16 cancellation atomic

Type: correctness / Studio workflow
Status: resolved
Label: ready-for-agent
Blocked by: None

## What to build

A worker-claim race cannot lose cancellation; the route returns the actual accepted or terminal state.

## Acceptance criteria

- [x] A worker-claim race cannot lose cancellation; the route returns the actual accepted or terminal state.
- [x] Cancellation rereads and conditionally updates inside one transaction, checking the affected row count.
- [x] A deterministic worker-claim interleaving proves the request is retained or truthfully reported as already terminal.
- [x] Add focused behavior or route tests for the changed seam and record exact results; do not infer economic qualification from fixture tests.

## Boundaries

Findings: B1. Read both validation reports and the repository context/ADRs before implementation. Work only this ticket in its own feature worktree from current main after blockers resolve. Production Search capacity remains fail-closed; diagnostic Ticket 136 is separate.

## Completion

The main agent reviews the diff and focused verification, records limitations and an evidence-backed Answer, then integrates according to repository policy. Use only the repository-approved author/committer identity.

## Answer

Ticket 16 cancellation now acquires a SQLite write transaction before rereading the durable job and conditionally updating its current status. The store checks the affected row count and returns the persisted row if the compare-and-set misses. The route returns the accepted cancellation state or a terminal state, and reports a conflict when an active job has no persisted cancellation request.

Evidence:

- `python -m pytest gridlab-studio/tests/test_ticket60_ticket16_jobs.py -q` — 6 passed, including a deterministic HTTP route interleaving where a second SQLite connection claims the job immediately before cancellation begins; the response and persisted row both retain `cancellation_requested=True`.
- `python -m ruff check gridlab-studio/backend/studio_runs.py gridlab-studio/backend/app.py gridlab-studio/tests/test_ticket60_ticket16_jobs.py` — passed.
- `git diff --check` — passed.

The test uses synthetic job records and SQLite; it verifies cancellation persistence only and provides no economic qualification. No production Search job was submitted and the Search capacity guard was not changed. The focused run reports existing Pydantic field-shadowing, FastAPI startup-event, and Starlette/httpx deprecation warnings.

