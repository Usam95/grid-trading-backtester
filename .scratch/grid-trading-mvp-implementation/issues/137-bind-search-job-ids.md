# 137 — Bind Search projects to returned job IDs

Type: correctness / Studio workflow
Status: resolved
Label: ready-for-agent
Blocked by: None

## What to build

Fresh, active reuse, and cache-hit Search creation bind the exact returned job ID atomically; Ticket 16 and Candidates resolve it.

## Acceptance criteria

- [x] Fresh, active reuse, and cache-hit Search creation bind the exact returned job ID atomically; Ticket 16 and Candidates resolve it.
- [x] Project references.search equals the returned job.id on fresh, active reuse, and cache-hit paths; identity.family remains a separate job field.
- [x] A stale or failed binding cannot leave a project pointing to an unrelated job; route readers resolve the exact referenced job.
- [x] Add focused behavior or route tests for the changed seam and record exact results; do not infer economic qualification from fixture tests.

## Boundaries

Findings: X1 X4. Read both validation reports and the repository context/ADRs before implementation. Work only this ticket in its own feature worktree from current main after blockers resolve. Production Search capacity remains fail-closed; diagnostic Ticket 136 is separate.

## Completion

The main agent reviews the diff and focused verification, records limitations and an evidence-backed Answer, then integrates according to repository policy. Use only the repository-approved author/committer identity.

## Answer

Search creation now binds `project.references.search` to the exact returned
`job.id` for fresh jobs, active-job reuse, and cache-hit jobs. Fresh and cached
jobs are inserted with the project update in one SQLite transaction. Active
reuse verifies the persisted job belongs to the project and has the requested
cache identity, then updates only the project; it does not rewrite a possibly
newer worker status snapshot. The transaction checks the expected project
revision and rejects a mismatched job/reference pair before commit.

Focused verification passed:

- `gridlab-studio/tests/test_ticket56_parameter_search.py::test_search_preview_start_get_cancel_and_reattach_are_project_scoped`
- `gridlab-studio/tests/test_ticket66_search_domain_identity.py::test_completed_search_cache_survives_an_admission_revision_change`
- `gridlab-studio/tests/test_ticket66_search_domain_identity.py::test_active_search_reuse_binds_exact_job_without_overwriting_newer_progress`
- `gridlab-studio/tests/test_ticket66_search_domain_identity.py::test_stale_search_binding_does_not_insert_job_or_change_project_reference`

The route fixture confirmed Candidates resolves the bound job's family identity
and Ticket 16 reaches its completed-job validation through the exact returned
job ID. Planner admission was stubbed only inside identity-behavior fixtures;
no Search worker ran, no economic evidence was produced, and the production
fail-closed capacity guard was not changed or qualified.
