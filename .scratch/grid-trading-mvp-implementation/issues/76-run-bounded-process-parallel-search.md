# 76 — Run bounded process-parallel research search

**What to build:** Execute independent admitted trials concurrently across a
bounded number of local worker processes while preserving deterministic trial
identity, durable progress, cancellation, restart recovery, and immutable
evidence.

**Blocked by:** 72 — Expand a lightweight durable research-progress seam; 75 —
Reuse preprocessing and exact trial results.

**Status:** resolved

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

## Answer

Implemented bounded deterministic process-parallel search on
`codex/ticket-76-parallel-research-search`. Tickets 72 and 75 were confirmed
merged in the integration ancestry before implementation: Ticket 72 merge
`68fd9d4`, Ticket 75 primary merge `c022d64`, and its corrective merge
`4e5a672`, with integration tip `9290ba0`.

The canonical search path now uses a Windows-spawn-safe bounded process pool
with a conservative default of two workers and a hard maximum of eight. The
coordinator owns ordered admission, durable trial claims, leases, cancellation,
retry/restart recovery, terminal family state, and artifact publication.
Workers receive frozen compact request/trial descriptors, reuse admitted
browser/panel data and cache state within their process, and return only compact
outcomes plus references to atomically staged immutable artifact sections. Full
evidence never crosses the process queue. The serial compatibility path and
canonical process path retain the same reviewed trial and engine identities.

Evidence:

- Serial/parallel parity passed for one, two, and four workers across five
  deterministic CPU-bound trials. Completion order was intentionally observed
  separately from the ordinal-sorted result list; output order and fingerprints
  remained identical, and ranking inputs are consumed from durable ordinal
  state rather than completion order.
- Cancellation stopped admission, terminated active processes safely, reported
  no active workers, and preserved the durable cancellation contract. Duplicate
  same-owner claims were rejected; stale RUNNING trials were reclaimed to
  PENDING after coordinator lease expiry. A killed worker was retried and then
  raised a resumable failure without a false completion or leftover partial
  staging directory. Corrupt section bytes were rejected before publication.
- A three-trial canonical SOLEUR family ran under Windows `spawn` against a
  generated verified production-archive fixture. The run reported throughput
  `0.081/s`, parallel efficiency `0.768`, CPU utilization `152.3%`, memory
  high-water `260849664` bytes, and process-message bytes `67370`; all three
  artifacts were verified as computed and then discarded from private staging
  after durable handoff.
- Durable V2 progress now exposes configured workers, active workers, queued
  trials, completed throughput, parallel efficiency, CPU utilization, memory
  high-water, process-message bytes, and existing bounded ETA inputs through
  the lifecycle and job contracts. Schema migration and narrow heartbeat tests
  cover legacy lifecycle rows and no-detail-read progress updates.
- Focused backend verification passed: `73` tests covering Ticket 76 plus
  Tickets 64, 68, 72, 75, 56, 73, 74, and the Studio contract. Changed-file
  Ruff passed. Research V2 frontend verification passed install, contract
  generation, typecheck, unit tests (`11` files, `71` tests), and build.

The typed Studio frontend fast verifier remains blocked by the pre-existing
`GridLabBlockedPostureInterval` export missing from `frontend-typed/src/research/port.ts`;
that unrelated frontend contract issue was not changed. Existing Pydantic and
FastAPI/Starlette deprecation warnings and the host PowerShell profile's
missing Anaconda executable remain. The complete historical gate and browser
suite were not run because this request called for focused verification. No
remote execution, SQLite evidence transport, search-generation change,
financial-semantic change, or real-funds authority was added.

The required feature commit SHA and final no-ff merge SHA are recorded in the
completion addendum after the feature commit and merge.

## Answer — final merge addendum

The required feature commit is
`a525557751161fae8cdc2d3e16e0184eceff73cc` with message
`perf(research): execute trials in bounded processes`. It was authored and
committed as `usam.sersultanov@gmail.com` on
`codex/ticket-76-parallel-research-search`.

That feature tip was merged with `--no-ff` into
`codex/regime-aware-research-studio-migration` at merge commit
`0653d7cafa6164d4283dcb62c4c3385e1d3e0420`. The merge commit author and
committer are both `usam.sersultanov@gmail.com`; Tickets 72 and 75 remain
confirmed in the merged ancestry. The integration worktree was clean before
the merge.
