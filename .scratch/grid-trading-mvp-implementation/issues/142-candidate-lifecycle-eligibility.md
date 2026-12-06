# 142 — Define candidate lifecycle eligibility

Type: correctness / Studio workflow
Status: resolved
Label: ready-for-agent
Blocked by: 137, 138

## What to build

Record the project lifecycle contract and require the exact completed eligible Search evidence at candidate decision time.

## Acceptance criteria

- [x] Record the project lifecycle contract and require the exact completed eligible Search evidence at candidate decision time.
- [x] The ticket records whether project lifecycle is manual or evidence-derived before code changes.
- [x] A manually completed project cannot produce a candidate decision without the exact bound completed eligible Search evidence.
- [x] Add focused behavior or route tests for the changed seam and record exact results; do not infer economic qualification from fixture tests.

## Boundaries

Findings: X6. Read both validation reports and the repository context/ADRs before implementation. Work only this ticket in its own feature worktree from current main after blockers resolve. Production Search capacity remains fail-closed; diagnostic Ticket 136 is separate.

## Decision — project lifecycle contract (recorded before code changes)

Project lifecycle is operator-managed workflow progress. `draft`, `ready`, `running`, and `completed` are not derived from Search status, and `completed` alone is not research evidence. A candidate decision requires the project to be `completed`, the exact job ID bound in `project.references.search` to exist, belong to the same project, and be `COMPLETED`, plus the exact requested candidate to remain eligible under the current complete Search family and its bound strict data/evidence. The decision write must revalidate that evidence. `candidate_selected` and `handed_off` remain verified decision/preparation outcomes. None of these states claims profitability or grants Paper, Testnet, or live authority.

## Completion

The main agent reviews the diff and focused verification, records limitations and an evidence-backed Answer, then integrates according to repository policy. Use only the repository-approved author/committer identity.

## Answer

Project lifecycle is operator-managed workflow progress. Candidate decisions now require lifecycle `completed`, the exact Search job ID bound by the project to resolve to a `COMPLETED` job belonging to that same project, and the request to identify that exact Search job. The existing candidate evidence view must still mark the exact requested candidate eligible, and the existing atomic write revalidates the evidence before recording the decision. The lifecycle vocabulary and its separation from evidence are recorded in the operator-studio domain context and ADR 004. No state in this workflow grants trading authority.

Evidence:

- `python -m pytest gridlab-studio/tests/test_ticket142_candidate_lifecycle.py -q -p no:cacheprovider` — 8 passed. The route-level cases reject missing, unavailable, mismatched, cross-project, incomplete, or lifecycle-ineligible Search bindings without mutating the project or storing a decision. A completed exact binding reaches the candidate evidence check; a different candidate Search ID is rejected before evidence evaluation.
- `ruff check --no-cache gridlab-studio/backend/app.py gridlab-studio/tests/test_ticket142_candidate_lifecycle.py` — passed.
- `git diff --check` — passed.
- Also attempted the existing positive candidate readiness route fixture. It fails on the unchanged `main` baseline with `AttributeError` because its synthetic panel request/binding omits the current `qualification_track` field; this pre-existing stale-fixture failure is outside Ticket 142.

The focused tests use a temporary SQLite store and synthetic job records; they establish lifecycle and identity gating, not candidate economics or qualification. Test output included existing Pydantic field-shadowing and FastAPI lifespan deprecation warnings. No Search job was submitted and the production Search capacity guard was not changed.
