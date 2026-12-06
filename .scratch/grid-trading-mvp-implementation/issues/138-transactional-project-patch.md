# 138 — Make project PATCH transactional and protect references

Type: correctness / Studio workflow
Status: resolved
Label: ready-for-agent
Blocked by: None

## What to build

A store-level expected-revision CAS rejects competing writes; generic PATCH rejects every protected reference field.

## Acceptance criteria

- [x] A store-level expected-revision CAS rejects competing writes; generic PATCH rejects every protected reference field.
- [x] The revision check and replacement happen in one database transaction, including competition from other processes or bind routes.
- [x] Generic PATCH rejects data, configuration, benchmark, search, results, and candidate reference writes; verified bind routes still work.
- [x] Add focused behavior or route tests for the changed seam and record exact results; do not infer economic qualification from fixture tests.

## Boundaries

Findings: X2 X8. Read both validation reports and the repository context/ADRs before implementation. Work only this ticket in its own feature worktree from current main after blockers resolve. Production Search capacity remains fail-closed; diagnostic Ticket 136 is separate.

## Completion

The main agent reviews the diff and focused verification, records limitations and an evidence-backed Answer, then integrates according to repository policy. Use only the repository-approved author/committer identity.

## Answer

Resolved on `codex/ticket-138-transactional-project-patch`, based on main at
`3cb0762b57d5987de34a254117dae3d1a5816d84`.

- Added `SqliteStudioRunStore.update_project_atomic`: `BEGIN IMMEDIATE` serializes
  writers; the persisted revision is checked and the replacement commits in the
  same transaction, with rollback on failure. The project PATCH route maps a
  store-level revision conflict to HTTP 409.
- Generic project PATCH rejects writes to all six protected reference fields.
  Existing data and candidate references retain their binding-specific errors;
  verified binding routes continue through their existing store methods.
- Focused verification command:
  `& 'C:\Users\W4TV5V8\PROJECTS\Codex\backtester\.venv\Scripts\python.exe' -m pytest 'gridlab-studio/tests/test_ticket138_project_patch_cas.py' 'gridlab-studio/tests/test_ticket52_research_projects.py::test_rename_and_resume_update_increments_revision_without_binding_references' 'gridlab-studio/tests/test_ticket52_research_projects.py::test_candidate_reference_requires_verified_decision_endpoint' 'gridlab-studio/tests/test_ticket56_parameter_search.py::test_search_preview_start_get_cancel_and_reattach_are_project_scoped' -q`
  Result: **10 passed**. Both SQLite connections read revision 1; the first
  update succeeds and the stale second update is rejected. The run also covers
  all six protected PATCH fields and the fixture-backed Search binding route.
- A separate Ticket 53 data-binding route test could not initialize because the
  isolated worktree has no synchronized production archive. It was not used as
  evidence. The Search route fixture replaces admission with a test result and
  suppresses its worker; it verifies binding behavior only, not Search capacity,
  execution, or economic qualification.
- Existing Pydantic shadowing, FastAPI `on_event`, and Starlette/httpx
  deprecation warnings remain. Production Search capacity admission is unchanged
  and remains fail-closed; no economic qualification is claimed.
