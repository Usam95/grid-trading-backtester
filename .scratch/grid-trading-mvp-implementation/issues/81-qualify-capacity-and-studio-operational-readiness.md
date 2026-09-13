# 81 — Qualify capacity and Studio operational readiness

**Type:** implementation / performance / operator-studio

**What to build:** Make durable staged research operationally bounded for
  normal Studio use: lifecycle status stays small, detailed trial outcomes are
  navigable without loading one giant job snapshot, cache reuse uses the real
  production identity path, worker failures and terminal rejections are
  reported correctly, and the typed Studio frontend passes verification.

**Blocked by:** 80 — Close staged-search evidence integrity gaps. Ticket 80
must establish the evidence and finalist contracts before capacity measurements
can be trusted.

**Status:** resolved

## Why this ticket exists

Ticket 79 honestly recorded missed heartbeat and metadata budgets, and its
10,000-trial result measured compact harness generation plus a small finalist
sample rather than the production staged-search path. The current status
adapter still serializes/parses all compact trial records, the capacity cache
probe is not the production cache, the process pool has an untested
result-before-worker-exit race, rejected trials do not advance sealed progress,
and the typed frontend has a missing exported posture type.

## Required behaviour

- Keep the durable lifecycle row and operator polling payload bounded. Do not
  serialize every compact trial into every heartbeat/status response. Detailed
  trial outcomes are available through a paginated or ordinal/identity-scoped
  query, while status exposes counts, phase, finalists, and checkpoint facts.
- Exercise the real research cache and immutable artifact store for reuse,
  including identity changes that must invalidate reuse. A local dictionary
  probe is not capacity evidence.
- Treat a worker result that is queued immediately before process exit as a
  successful result, not as a crash or duplicate retry. Preserve bounded retry,
  cancellation, restart, and worker-ownership semantics.
- Count rejected trials as terminal for progress, completion, and ETA
  calculations. Counters must agree across lifecycle, job status, and final
  summaries.
- Make the typed Studio frontend expose the backend posture evidence contract
  it consumes and pass typecheck. The UI must distinguish progress states and
  evidence categories without recalculating financial metrics.
- Rework the capacity qualification harness so the measured staged-family
  path invokes the production orchestration, persistence, cache, and status
  seams. Clearly separate compact orchestration capacity from full canonical
  replay capacity.
- Keep the published capacity result honest: if full 10,000-trial canonical
  replay is not measured, it remains explicitly `UNQUALIFIED`.

## Acceptance criteria

- [x] Lifecycle/heartbeat status for a large staged job remains within the
      declared metadata budget and does not parse or return the full trial
      ledger on every poll.
- [x] Detailed trial navigation returns only the requested page/ordinal and
      does not reload or rerun the complete result.
- [x] A production-path cache test proves a valid exact reuse, an economic or
      engine identity miss, and durable artifact linkage after restart.
- [x] A process-pool regression test covers result delivery followed by worker
      exit, plus retry and cancellation behavior.
- [x] Rejected trials advance terminal progress and appear consistently in
      lifecycle counts, job status, and final summaries.
- [x] The affected typed frontend typecheck and focused component tests pass,
      including posture/transition evidence rendering.
- [x] A bounded production-path staged run proves persistence, restart,
      status polling, cache reuse, and finalist evidence without replaying
      thousands of full canonical trials.
- [x] The capacity report distinguishes proven, missed, environment-specific,
      compact-orchestration, and unqualified full-canonical limits.

## Verification and execution budget

- Run focused backend tests for lifecycle/status persistence, cache reuse,
  process parallelism, and terminal counts.
- Run focused typed frontend typecheck and affected component tests.
- Run one bounded integration family, preferably 16–64 trials, with restart,
  cancellation, cache reuse, and at least one finalist.
- Re-run only the Ticket 79 capacity probes affected by the implementation.
  A 10,000-trial compact persistence/orchestration measurement may be run once
  as a final qualification probe, but a 10,000-trial full canonical replay is
  optional and must not be part of ordinary regression verification.
- Existing valid artifacts and unchanged trial identities should be reused;
  correctness must still be proven with targeted identity-miss tests.

## Non-goals

- Do not claim that compact-outcome throughput equals full economic replay
  capacity.
- Do not change the strategy, accounting, evidence semantics, or venue
  authority model.
- Do not rerun the complete historical test matrix or all thousands of trials
  after every code change.
- Do not introduce a second durable job store.

## Agent handoff

- Feature branch: `codex/ticket-81-capacity-studio-readiness`
- Required commit message: `perf(studio): bound research capacity and operational status`
- The agent must report payload sizes before/after, bounded integration trial
  count, cache hit/miss evidence, worker-race result, frontend verification,
  benchmark scope, commit SHA, merge state, and any remaining unqualified
  capacity claims.

## Answer

Implemented and verified on `codex/ticket-81-capacity-studio-readiness`, then
merged into `codex/regime-aware-research-studio-migration` with `--no-ff`.
Ticket 80 was confirmed merged before implementation: its feature tip is an
ancestor of the integration target (`935de6c`).

- Status payloads now use a durable bounded metadata projection and a maximum
  32-trial compact preview. Lifecycle rows cap worker history and finalist /
  neighborhood metadata; detailed result bodies never enter lifecycle or
  operator responses. Results use an ordinal-scoped compact trial read and
  immutable artifact sections remain separate. In the affected Ticket 79
  measurement, the old full metadata payload was 11,155,116 bytes; the new
  10,000-row operator projection was 41,582 bytes. The full compact job
  snapshot was 11,430,456 bytes and is not used for polling.
- The bounded production path ran 32 trials through
  `execute_research_search_job`, the real SQLite job/artifact store, cache
  lookup, status projection, and one finalist. The first run completed with
  32 executed trials and 32 immutable artifact bindings; after a cold
  process-cache clear, a new store instance reused all 32 (`executed=0`,
  `reused=32`) and retained finalist ordinal 0 / winner eligibility. A
  changed fees/economic configuration plus engine/build identities produced a
  distinct cache key and no reusable artifact.
- The process pool now drains a final queued result before replacing an exited
  worker. The regression test delivers a `COMPLETED` result with an already
  dead worker and proves no retry/replacement occurs. Ticket 76 focused tests
  continue to cover retry, cancellation, restart, and worker ownership.
- `REJECTED` trials are terminal for attempted/sealed progress. The regression
  path agrees at every layer: attempted=1, rejected=1, lifecycle terminal
  summary=job status, and final progress=100.
- The missing `GridLabBlockedPostureInterval` and
  `GridLabTransitionPostureEvidence` exports were added to both typed Studio
  ports. Typed frontend typechecks passed; affected typed tests passed (5
  files / 43 tests), and research-v2 tests passed (11 files / 73 tests).
  Financial calculations remain backend-owned.
- The staged qualification now measures the production orchestration,
  persistence, cache, and status seams separately from compact capacity. The
  one permitted 10,000-row probe retained 10,000 compact outcomes, persisted
  safely after restart, and verified 8 canonical finalist artifacts; it did
  not replay 10,000 canonical trials. Full 10,000-trial canonical replay is
  explicitly `UNQUALIFIED`.

Focused verification passed:

- Ticket 81 regressions: 4 tests; Ticket 74 migration regression; Ticket 80
  compatibility suite; Ticket 68/72/73/75/76 lifecycle, metadata, artifact,
  reuse, and process-pool suites.
- Typed Studio and research-v2 typechecks; focused frontend component tests
  above.
- `git diff --check`; feature and integration worktrees were clean at their
  final checkpoints.

Warnings: the PowerShell profile reports a missing Anaconda executable; test
runs also emit existing Pydantic field-shadowing and FastAPI/httpx lifecycle
deprecation warnings. The qualification figures are workstation-specific;
the bounded production probe uses deterministic injected trial dependencies,
while the real orchestration/store/cache/artifact/status seams are exercised.
No full canonical 10,000-trial capacity claim is made and the historical
Ticket 69–79 matrix was not rerun.

Feature commit: `fb75831`.

Merge commit: `ac1f26d511e0f2a1d1f45787deae36221c4ff008`.
