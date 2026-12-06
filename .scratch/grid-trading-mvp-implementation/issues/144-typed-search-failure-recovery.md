# 144 — Bound Search retries by typed failure cause

Type: correctness / Studio workflow
Status: resolved
Label: ready-for-agent
Blocked by: None

## What to build

Typed permanent and transient failure states replace message matching; retries have a persisted limit across restarts.

## Acceptance criteria

- [x] Typed permanent and transient failure states replace message matching; retries have a persisted limit across restarts.
- [x] Retry decisions use typed failure causes and a persisted attempt budget, never exception-message substrings.
- [x] Restart recovery stops exhausted deterministic jobs and preserves bounded transient retry/cancel behavior.
- [x] Add focused behavior or route tests for the changed seam and record exact results; do not infer economic qualification from fixture tests.

## Boundaries

Findings: B2. Read both validation reports and the repository context/ADRs before implementation. Work only this ticket in its own feature worktree from current main after blockers resolve. Production Search capacity remains fail-closed; diagnostic Ticket 136 is separate.

## Completion

The main agent reviews the diff and focused verification, records limitations and an evidence-backed Answer, then integrates according to repository policy. Use only the repository-approved author/committer identity.

## Answer

Search worker failures now carry a typed `failure_kind`: plan/admission and
identity errors are permanent, progress-persistence errors are transient, and
unclassified worker exceptions default to transient without inspecting message
text. Each job persists `attempt_count` and `max_attempts` in the existing
SQLite lifecycle metadata; the default budget is three worker attempts. Claims
increment the budget atomically. Permanent failures and exhausted jobs become
terminal, including stale final-attempt jobs found during restart recovery.
Cancellation remains a one-way terminal transition.

Focused verification passed:

- `pytest gridlab-studio/tests/test_ticket64_research_job_lifecycle.py -q` — 15 passed. The behavior tests prove that a transient exception containing “identity” remains retryable, a typed permanent error with no marker is terminal, a custom two-attempt budget and failure kind survive SQLite reopen, and a stale exhausted worker is not dispatched. The module also covers cancellation and stale lease recovery.
- `pytest gridlab-studio/tests/test_studio_contract.py -q -k 'contract_is_explicit_in_openapi'` — 1 passed. The lifecycle module also asserts the OpenAPI failure-kind enum and retry bounds.
- `python -m ruff check` on the four changed Python files — passed.
- `python tools/export_studio_openapi.py` with the feature worktree's `gridlab-studio` on `PYTHONPATH`, followed by `openapi-typescript` 7.13.0 for both frontends — both OpenAPI documents and TypeScript contracts include the new fields.
- `git diff --check` — passed.

The broader `pytest gridlab-studio/tests/test_studio_contract.py -q` run had
two unrelated backtest response assertion failures: the response includes
`quote_asset: "USDT"`, while the fixture's expected specification omits it.
The isolated OpenAPI assertion passed. Existing Pydantic field-shadowing and
FastAPI/Starlette deprecation warnings remain.

No production Search job was run. This does not establish economic
qualification; Search capacity remains fail-closed.
