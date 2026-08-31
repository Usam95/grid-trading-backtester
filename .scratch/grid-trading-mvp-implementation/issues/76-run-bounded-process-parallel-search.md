# 76 — Run bounded process-parallel research search

**What to build:** Execute independent admitted trials concurrently across a
bounded number of local worker processes while preserving deterministic trial
identity, durable progress, cancellation, restart recovery, and immutable
evidence.

**Blocked by:** 72 — Expand a lightweight durable research-progress seam; 75 —
Reuse preprocessing and exact trial results.

**Status:** ready-for-agent

## Required behaviour

- Use a bounded process-based worker pool for CPU-bound canonical trials.
- Keep the coordinator authoritative for trial ordinal, lifecycle, leases,
  cancellation, retries, and terminal family state.
- Send compact immutable input descriptors to workers and receive compact
  summaries plus sealed artifact references; do not transfer full evidence
  payloads through process messages.
- Let workers reuse process-local admitted arrays and preprocessing caches.
- Preserve deterministic results independent of worker count and completion
  order.
- Recover safely when a worker exits, the coordinator restarts, or cancellation
  occurs while trials are active.
- Expose configured workers, active workers, queued trials, completed throughput,
  and truthful ETA inputs through backend-owned progress.

## Acceptance criteria

- [ ] Serial and parallel execution produce identical trial identities,
      fingerprints, compact outcomes, and final family state.
- [ ] Parallel completion order cannot change deterministic ranking or winner
      eligibility.
- [ ] Cancellation stops admitting new work, preserves sealed artifacts, and
      marks interrupted work resumable or cancelled according to the existing
      contract.
- [ ] A killed worker cannot leave a trial falsely completed or corrupt another
      trial's artifact.
- [ ] Worker count is bounded and defaults conservatively for the host.
- [ ] A representative multi-trial CPU-bound family demonstrates meaningful
      throughput gain and reports parallel efficiency.
- [ ] Windows process-spawn behaviour is covered in a real supported environment.

## Required verification

- Add serial/parallel parity tests for one, two, and several workers.
- Add worker crash, coordinator restart, cancellation, duplicate claim, and
  partial-artifact fault tests.
- Measure throughput, CPU utilization, memory high-water mark, and process-message
  bytes for a bounded real-engine family.
- Run focused durable-job, artifact, cache, search, and V2 progress tests.

## Non-goals

- Do not distribute work to remote machines.
- Do not make SQLite a high-volume evidence transport.
- Do not change search generation or financial semantics.

## Agent, branch, and completion

GPT-5.6 Luna may implement the coordinator/worker mechanics. The main agent must
review determinism, process safety, Windows behaviour, and failure recovery.

- Integration base: `codex/regime-aware-research-studio-migration` with Tickets 72 and 75 merged
- Feature branch: `codex/ticket-76-parallel-research-search`
- Required commit message: `perf(research): execute trials in bounded processes`

Use the required personal Git identity. Append an evidence-backed `## Answer`
with parity, fault recovery, throughput, CPU/memory measurements, tests, commit
SHA, merge state, warnings, and remaining risks.
