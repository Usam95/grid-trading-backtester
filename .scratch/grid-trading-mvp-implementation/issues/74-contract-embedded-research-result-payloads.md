# 74 — Contract embedded research-result payloads

**What to build:** Complete the persistence migration by moving every production
reader to immutable trial artifacts and retiring full detailed results embedded
inside research job JSON. Existing databases must migrate safely and remain
recoverable.

**Blocked by:** 73 — Migrate trials to immutable result artifacts.

**Status:** resolved

## Required behaviour

- Inventory and migrate all API, worker, Results, audit, export, cache, restart,
  and test readers that still depend on embedded detailed results.
- Provide an idempotent migration that extracts legacy embedded results into
  verified artifacts before compacting job records.
- Preserve original job/trial/result identities and timestamps.
- Make interruption during migration recoverable without deleting the legacy
  source before the artifact is sealed and verified.
- Stop new jobs from writing full detailed results into lifecycle payloads.
- Retain an explicit supported compatibility policy for databases not yet
  migrated.

## Acceptance criteria

- [x] No production heartbeat, job-list, result-overview, restart, or cache path
      parses an embedded detailed result.
- [x] Migration is idempotent and resumes safely after interruption at each
      write/verify/compact boundary.
- [x] Migrated jobs expose the same project, job, trial, result, benchmark,
      configuration, and evidence identities.
- [x] New completed jobs keep compact job records and artifact references only.
- [x] Legacy source data is retained until artifact digest and semantic parity
      checks pass; material deletion is outside this ticket unless explicitly
      approved.
- [x] Focused migration and real-backend workflow tests pass against a copy of a
      representative large Studio database.

## Required verification

- Add interrupted-migration tests for every durable checkpoint.
- Compare API projections and result metrics before and after migration.
- Measure database row sizes and load latency before and after contraction.
- Run focused store migration, worker restart, Results, audit, and browser
  reattachment tests.

## Non-goals

- Do not delete user archives or original databases.
- Do not introduce preprocessing reuse, parallel execution, or a compiled kernel.
- Do not change result semantics or ranking.

## Answer

Implemented the safe expand–migrate–contract completion on top of Ticket 73.
Ticket 73 is confirmed merged into
`codex/regime-aware-research-studio-migration` at merge commit `615cb90`
(implementation commit `f889302`). Ticket 74 adds only additive preservation
and checkpoint tables: exact legacy job JSON is retained in
`studio_research_legacy_job_payloads`, job/trial migration stages are durable
in `studio_research_result_migrations` and
`studio_research_trial_result_migrations`, and the schema ledger records
sequence 74 as `research-search-result-contract/v1` with checksum validation.

The migration commits each boundary in order: `SOURCE_PRESERVED`,
`ARTIFACT_SEALED`, `ARTIFACT_VERIFIED`, `ARTIFACTS_VERIFIED`, and
`JOB_COMPACTED`. It verifies every Ticket 73 artifact section, artifact/result
digests and byte lengths, all project/job/trial/result/configuration/dataset/
range/benchmark/engine/build identities, and the compact overview semantic
projection before replacing the job row. Original source and timestamps remain
available through the explicit read-only compatibility policy
`read-only-preserved-source-v1`; no user data or original database is deleted.
Failed rows remain preserved and resumable, and rerunning an interrupted or
completed migration is idempotent.

New Research Studio jobs are created with `result_storage="artifacts"`.
Persistence artifactizes completed trial writes before storing the compact job
row, and production workers/service writes reject embedded storage. Heartbeat,
status, list, restart, Results catalogue, and generic cache paths use
lifecycle/summary state only; a production Results read first completes a
controlled terminal migration for an old row and then reads immutable
artifacts. The detailed adapter is opt-in for direct legacy compatibility
callers only.

Verification evidence:

- The representative large-database test seeds a 10,000-point result in a
  temporary Studio database, closes and copies it, then migrates the copy.
  Source job row: `362,373` bytes; compact job row: `3,959`; preserved source:
  `362,373`; immutable artifact sections: `25,995`; compact summary: `3,959`;
  logical indexed-key bytes: `1,792`.
- The same fixture measured result-free legacy status loading at `18.008 ms`
  and compact status loading at `0.450 ms` in the focused run. Before/after
  Results projections retained identical project, job, trial, result,
  benchmark, configuration, evidence, overview, and provenance identities and
  metrics.
- Ticket 74: 10 passed, including interruption/restart at all five durable
  checkpoints, exact source preservation, parity, idempotence, result-free
  status/list reads, status-only cache lookup, artifact-only production Results
  reads, and strict production persistence. The adjacent Ticket 66/68/73
  regression subset passed 58 tests after the final reader contraction. The
  final adjacent focused collection contains 125 tests and passed.
- Real-backend browser reattachment workflow
  `ticket-15-resumable-research.spec.ts`: 1 passed in 12.5 s. Python
  compilation, Ruff, and `git diff --check` passed.

The required feature commit is `aea68d9114ed22b85a36acb3a7fcbd22ebf0194e`
with message `refactor(research): retire embedded result payloads`, authored
and committed as `usam.sersultanov@gmail.com`. The required no-ff merge into
`codex/regime-aware-research-studio-migration` is the final handoff step; its
merge SHA will be recorded after merge.

Known warnings/risks: existing Pydantic field-shadowing and FastAPI/
Starlette/httpx deprecation warnings remain. The measured database is a
representative synthetic large-result copy, not a production archive; no
production database was changed. The preserved legacy compatibility source is
intentionally retained because disposal is outside this ticket.

## Answer — final merge addendum

The reviewed Ticket 74 feature tip `d67ec6072e5ba565cc395d8b2a6ffbfffee20cd5`
(including required implementation commit
`aea68d9114ed22b85a36acb3a7fcbd22ebf0194e`) was merged with `--no-ff` into
`codex/regime-aware-research-studio-migration` at merge commit
`f41f4aeab87efa9b48e72772190e876d823c2eea`. The merge commit author and
committer are both `usam.sersultanov@gmail.com`.

## Agent, branch, and completion

GPT-5.6 Luna may implement the mechanical reader migration and tests. The main
agent must review migration safety and any cleanup operation.

- Integration base: `codex/regime-aware-research-studio-migration` with Ticket 73 merged
- Feature branch: `codex/ticket-74-contract-embedded-results`
- Required commit message: `refactor(research): retire embedded result payloads`

Use the required personal Git identity. Append an evidence-backed `## Answer`
with migration checkpoints, parity evidence, latency/size measurements, tests,
commit SHA, merge state, warnings, and remaining risks.
