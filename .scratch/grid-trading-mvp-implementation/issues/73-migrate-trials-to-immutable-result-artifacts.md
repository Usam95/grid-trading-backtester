# 73 — Migrate trials to immutable result artifacts

**What to build:** Persist every completed trial as an immutable, independently
addressable result artifact while keeping the research job and Results overview
small and fast. Detailed sections must load only when requested and must retain
exact identity, provenance, and integrity checks.

**Blocked by:** 70 — Compact repeated transition-posture evidence; 72 — Expand a
lightweight durable research-progress seam.

**Status:** resolved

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

- [x] New job metadata remains below 100 KB for a representative single-trial
      job and grows only with compact trial summaries.
- [x] Overview reads do not deserialize detailed per-bar evidence.
- [x] Result sections fetch only their required artifact partitions and reuse a
      result-scoped cache during navigation.
- [x] Artifact digest and byte-length checks detect corruption before evidence
      is presented.
- [x] A migrated legacy result and its new artifact projection have identical
      economic metrics, identities, gate states, and provenance.
- [x] Restart, cancellation, and cache-hit jobs preserve artifact reachability.
- [x] Storage measurements report job-row, summary, detailed artifact, and index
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

## Answer

Implemented the migration as additive schema sequence 73
(`ticket-73-research-trial-artifacts-v1`). Existing job rows, databases, and
legacy embedded reads remain intact. New artifact jobs write compact lifecycle
and ranking summaries plus immutable metadata, bindings, and deterministic
gzip-compressed partitions for `overview`, `grid_and_trades`, `performance`,
`regimes_and_adaptation`, `robustness`, `evidence_and_audit`, and `compare`.
Artifact bindings carry project, job, ordinal, result, configuration, engine,
dataset, range, benchmark, build, schema, digest, and byte-length identity.
Cancellation materializes unfinished trials as `CANCELLED`; cache-hit aliases
reuse the immutable artifact safely and idempotently.

Representative 10,000-point synthetic single-trial measurement:

- Legacy embedded database: `962,560` bytes; job payload row `712,279`;
  compact summary `3,828`; detailed artifact `0`; logical index bytes `192`.
- Artifact database: `352,256` bytes; result-free job row `3,974`; compact
  summary `3,974`; immutable detailed partitions `90,714`; logical index bytes
  `1,704`.

The catalogue uses summary rows and a metadata-only reachability query.
Overview validates and reads only the `overview` partition; section requests
select exactly their requested compressed blob, verify the manifest, artifact
address, result digest/length, section digest/length, and gzip/JSON payload
before returning it. The V2 workspace caches sections by immutable result and
section key and renders the backend payload only after that integrity check.
Tests cover all seven sections and terminal outcomes, missing/truncated/
corrupt/wrong-identity artifacts, digest/length tampering, partial-write
rollback, cancellation, restart, cache-hit aliasing, legacy/new projection
parity, catalogue no-detail instrumentation, and the HTTP section route.

Focused verification:

- `test_ticket73_trial_artifacts.py`: 12 passed.
- Ticket 57 Results, Ticket 64 lifecycle, and Ticket 68 progress regressions:
  passed; Ticket 66/71/72 and Studio contract regressions: passed.
- V2 typecheck passed; V2 Vitest: 11 files / 71 tests passed; V2 production
  build passed; focused Ticket 57 Playwright deep-link/refresh: 2 passed.
- Ruff and `git diff --check` passed.

Tickets 70 and 72 are merged into the integration base at
`f737fd054a18d149a56bea5db36a009226899e38` and
`5929ad2bcb2a182755143ff35c8eadd8fe898920`, respectively. The required feature
commit SHA and final no-ff merge SHA are recorded in the completion handoff.

Known warnings/risks: the repository emits existing Pydantic and FastAPI/httpx
deprecation warnings; the broader `frontend-typed` typecheck remains blocked by
its pre-existing missing `GridLabBlockedPostureInterval` export, outside this
slice. The measurements are a synthetic representative fixture, and
`index_bytes` uses a logical indexed-key fallback because the bundled SQLite
build lacks `dbstat`. Ticket 74 still owns contraction of legacy compatibility
reads; no production database was migrated or deleted here.
