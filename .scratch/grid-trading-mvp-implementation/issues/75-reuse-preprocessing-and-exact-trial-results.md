# 75 — Reuse preprocessing and exact trial results

**What to build:** Avoid repeating identical data loading, normalization,
indicator preparation, and exact trial execution across one search or overlapping
search families. Reuse must be content-identified, deterministic, visible in
evidence, and invalidated by every economically relevant input change.

**Blocked by:** 73 — Migrate trials to immutable result artifacts.

**Status:** resolved

## Required behaviour

- Load and normalize admitted market arrays once per worker/process scope rather
  than rebuilding record objects for every trial.
- Identify reusable indicator traces by dataset, range, interval, classifier and
  every indicator input that can affect values.
- Identify reusable exact trial outcomes by dataset, range, benchmark,
  configuration, execution assumptions, engine, build, and evidence schema.
- Reuse exact completed trials across overlapping search families while
  retaining the source artifact identity and cache-hit provenance.
- Share immutable preprocessing safely; prevent strategy, engine, or worker state
  from leaking between trials.
- Bound cache memory and expose hit/miss/eviction diagnostics without making
  cache state part of economic evidence.

## Acceptance criteria

- [ ] Multiple trials sharing indicator inputs compute each shared trace once per
      appropriate worker scope.
- [ ] An exact previously completed trial is reused without canonical replay and
      remains linked to its immutable source artifact.
- [ ] Changing any economically relevant identity produces a cache miss.
- [ ] Cache reuse does not alter deterministic trial ordering, output identity,
      metrics, evidence, or winner eligibility.
- [ ] Memory remains bounded for long ranges and high-cardinality indicator
      families.
- [ ] Results and job status distinguish executed, reused, rejected, failed, and
      duplicate trials truthfully.

## Required verification

- Add identity matrix tests varying one input at a time.
- Add instrumentation tests counting archive loads, normalization passes,
  indicator calculations, and engine executions.
- Compare cached and uncached result fingerprints and economic evidence.
- Run focused search planning/execution, result artifact, and V2 status tests.
- Report cold/warm timings and memory high-water marks for a bounded family.

## Non-goals

- Do not share mutable strategy or accounting state.
- Do not use approximate similarity for cache hits.
- Do not add worker parallelism; Ticket 76 owns concurrency.

## Agent, branch, and completion

GPT-5.6 Luna may implement cache mechanics and tests. The main agent owns the
economic identity and mutable-state isolation review.

- Integration base: `codex/regime-aware-research-studio-migration` with Ticket 73 merged
- Feature branch: `codex/ticket-75-research-preprocessing-cache`
- Required commit message: `perf(research): reuse preprocessing and exact trials`

Use the required personal Git identity. Append an evidence-backed `## Answer`
with identity matrix, execution counts, timings, memory evidence, tests, commit
SHA, merge state, warnings, and remaining risks.

## Answer

Implemented exact content-identified preprocessing and trial reuse on
`codex/ticket-75-research-preprocessing-cache`. Ticket 73 was confirmed merged
before implementation: merge commit
`615cb90e77c2d80e3114211db6ede5687b5f95cb` is an ancestor of the integration
base `d99ee514e4e7c25eb7cac014b637b39bce79d5a2`.

The backend now freezes admitted candles and past-only indicator snapshots,
reuses raw arrays and indicator traces through a bounded LRU, and creates a
fresh strategy, engine, ledger, and data-source view for every replay. Exact
trial keys include dataset, range, benchmark, configuration, engine
configuration/execution assumptions, engine, build, and evidence schema. A
reused trial is admitted only after the durable store verifies the matching
immutable artifact binding, result identity, and an artifact section; the new
job links to the same artifact and records the source job/trial provenance.
Cache diagnostics are persisted separately from economic evidence, with entry
and byte bounds plus hit/miss/eviction counters. Trial and Results contracts
now distinguish `executed`, `reused`, `rejected`, `failed`, `duplicate`,
`invalid`, and `cancelled` states.

Evidence:

- Identity matrix tests changed each trial identity field independently:
  dataset, range, benchmark, configuration, engine configuration/execution
  assumptions, engine, build, and evidence schema. Preprocessing tests changed
  interval, classifier version, indicator input, lookback, and archive root.
- The overlap test executed 3 canonical trials for two overlapping families;
  the second family recorded 2 `reused` trials and 1 `executed` trial, with
  matching result/artifact identity and no replay for the reused trials.
  Instrumentation recorded 3 engine executions, 2 in-process trial hits, and
  3 trial misses. Preprocessing recorded 1 archive load, 1 normalization pass,
  1 indicator calculation, and a warm indicator hit.
- Cached and uncached engine runs retained identical final equity, fees, full
  equity curve, close series, and rejection outcomes. Shared candle extras and
  cached result summaries reject mutation attempts; fresh policy and ledger
  state prevents cross-trial leakage.
- The bounded timing/memory probe reported
  `cold=0.060140s`, `warm=0.001450s`, `peak=381193` traced bytes, and
  `cache_memory=77614` bytes under a `64 MiB` cache limit. A 3-entry cache
  eviction test also verified the entry and byte bounds.
- Focused verification passed: Ticket 75 `5` tests; Ticket 73 artifact
  regressions; Ticket 66, 74, 56, 64, 68, and 57 Studio regressions; Ticket
  13, 15, 69, and 70 engine/regime regressions; Research V2 Vitest (`11`
  files, `71` tests); Research V2 TypeScript typecheck; changed-file Ruff;
  new cache-module mypy; and `git diff --check`.

The repository fast verifier passed version and architecture checks but failed
the static quality ratchet on existing findings across the repository; the
changed cache module has no new Ruff or mypy findings after the final fix. The
separate typed Studio
frontend typecheck remains blocked by the pre-existing missing
`GridLabBlockedPostureInterval` export. Existing Pydantic and FastAPI/
Starlette/httpx deprecation warnings remain. No worker parallelism, approximate
matching, production archive mutation, or real-funds authority was added.

The required feature commit SHA and final no-ff merge SHA are recorded in the
completion addendum after the feature commit and merge.

## Answer — final merge addendum

The required feature commit is
`f0abccbe07d0855b0d4d6b9bab094f02e472ae61` with message
`perf(research): reuse preprocessing and exact trials`. It was authored and
committed as `usam.sersultanov@gmail.com` on
`codex/ticket-75-research-preprocessing-cache`.

That feature tip was merged with `--no-ff` into
`codex/regime-aware-research-studio-migration` at merge commit
`c022d643e65d1945a571e5456422e00944bb2bc8`. The merge commit author and
committer are both `usam.sersultanov@gmail.com`; Ticket 73 remains confirmed
in the merged ancestry.

## Answer — corrective merge addendum

Final review found that the production selection response has no top-level
`interval` or `symbol` fields. Follow-up commit
`98d67a86de49a917a303b3b1fa3b7b7f6a11e0a0` binds those cache identities to the
admitted dataset fields and the declared production `1m` interval, while
retaining the test/injected-selection seam. Its focused regression set passed.
The fix was merged with `--no-ff` into
`codex/regime-aware-research-studio-migration` at
`4e5a67246f8a8a76d640d122f1ad5cb04f64713a`, again with the required personal
author and committer identity. The integration branch is clean after the
completion documentation update.
