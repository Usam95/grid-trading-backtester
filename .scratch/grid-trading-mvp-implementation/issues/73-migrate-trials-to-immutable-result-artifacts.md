# 73 — Migrate trials to immutable result artifacts

**What to build:** Persist every completed trial as an immutable, independently
addressable result artifact while keeping the research job and Results overview
small and fast. Detailed sections must load only when requested and must retain
exact identity, provenance, and integrity checks.

**Blocked by:** 70 — Compact repeated transition-posture evidence; 72 — Expand a
lightweight durable research-progress seam.

**Status:** ready-for-agent

## Why this ticket exists

Four completed one-trial jobs grew the Studio database to about 1.38 GB. Each
job embedded roughly 344 MB of JSON. The selected-result overview needed only
about 125 KB, yet opening or validating the embedded result required processing
the full payload.

This ticket is the migrate phase of the persistence change.

## Required behaviour

- Store compact trial lifecycle/ranking summaries separately from immutable
  detailed result artifacts.
- Bind each artifact to project, job, trial ordinal, dataset, range, benchmark,
  configuration, engine, build, schema, digest, and byte length.
- Preserve every evaluated trial's immutable compact outcome, including rejected,
  failed, duplicate, cancelled, and completed states.
- Store high-volume per-bar evidence in a compressed columnar or equivalently
  bounded format suitable for lazy section reads.
- Store epoch/transition facts once; derived views reference the canonical facts
  rather than duplicating the payload.
- Let Results load catalogue and Overview data without materializing per-bar
  snapshots, grid/trade detail, or complete audit data.
- Detect missing, truncated, corrupted, or identity-mismatched artifacts and
  fail visibly.
- Read existing embedded jobs through a compatibility adapter.

## Acceptance criteria

- [ ] New job metadata remains below 100 KB for a representative single-trial
      job and grows only with compact trial summaries.
- [ ] Overview reads do not deserialize detailed per-bar evidence.
- [ ] Result sections fetch only their required artifact partitions and reuse a
      result-scoped cache during navigation.
- [ ] Artifact digest and byte-length checks detect corruption before evidence
      is presented.
- [ ] A migrated legacy result and its new artifact projection have identical
      economic metrics, identities, gate states, and provenance.
- [ ] Restart, cancellation, and cache-hit jobs preserve artifact reachability.
- [ ] Storage measurements report job-row, summary, detailed artifact, and index
      bytes separately.

## Required verification

- Add round-trip tests for each terminal trial state and each result section.
- Add corruption, missing artifact, wrong identity, and partial-write tests.
- Add query-count or instrumentation tests proving Overview does not read detail.
- Run focused durable-store, result-contract, Results UI, deep-link, and refresh
  tests.
- Report before/after database and artifact sizes for the representative job.

## Non-goals

- Do not remove compatibility reads yet; Ticket 74 owns contraction.
- Do not add cross-trial preprocessing reuse or parallel workers.
- Do not weaken the requirement to preserve every evaluated trial outcome.

## Agent, branch, and completion

GPT-5.6 Luna may implement this bounded migration. The main agent owns artifact
identity, atomicity, provenance, and backward-compatibility review.

- Integration base: `codex/regime-aware-research-studio-migration` with Tickets 70 and 72 merged
- Feature branch: `codex/ticket-73-immutable-trial-artifacts`
- Required commit message: `perf(research): persist immutable trial artifacts`

Use the required personal Git identity. Append an evidence-backed `## Answer`
with schema/migration results, sizes, lazy-read proof, tests, commit SHA, merge
state, warnings, and remaining risks.
