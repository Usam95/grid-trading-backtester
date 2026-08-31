# 74 — Contract embedded research-result payloads

**What to build:** Complete the persistence migration by moving every production
reader to immutable trial artifacts and retiring full detailed results embedded
inside research job JSON. Existing databases must migrate safely and remain
recoverable.

**Blocked by:** 73 — Migrate trials to immutable result artifacts.

**Status:** ready-for-agent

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

- [ ] No production heartbeat, job-list, result-overview, restart, or cache path
      parses an embedded detailed result.
- [ ] Migration is idempotent and resumes safely after interruption at each
      write/verify/compact boundary.
- [ ] Migrated jobs expose the same project, job, trial, result, benchmark,
      configuration, and evidence identities.
- [ ] New completed jobs keep compact job records and artifact references only.
- [ ] Legacy source data is retained until artifact digest and semantic parity
      checks pass; material deletion is outside this ticket unless explicitly
      approved.
- [ ] Focused migration and real-backend workflow tests pass against a copy of a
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

## Agent, branch, and completion

GPT-5.6 Luna may implement the mechanical reader migration and tests. The main
agent must review migration safety and any cleanup operation.

- Integration base: `codex/regime-aware-research-studio-migration` with Ticket 73 merged
- Feature branch: `codex/ticket-74-contract-embedded-results`
- Required commit message: `refactor(research): retire embedded result payloads`

Use the required personal Git identity. Append an evidence-backed `## Answer`
with migration checkpoints, parity evidence, latency/size measurements, tests,
commit SHA, merge state, warnings, and remaining risks.
