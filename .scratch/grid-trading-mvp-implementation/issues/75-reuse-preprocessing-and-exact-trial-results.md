# 75 — Reuse preprocessing and exact trial results

**What to build:** Avoid repeating identical data loading, normalization,
indicator preparation, and exact trial execution across one search or overlapping
search families. Reuse must be content-identified, deterministic, visible in
evidence, and invalidated by every economically relevant input change.

**Blocked by:** 73 — Migrate trials to immutable result artifacts.

**Status:** ready-for-agent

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
