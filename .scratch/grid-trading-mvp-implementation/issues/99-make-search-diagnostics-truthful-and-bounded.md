# 99 — Make bounded-search diagnostics truthful and bounded

**Type:** correctness / observability / research performance evidence

**System topic:** Backend-owned diagnostics for durable staged and
process-parallel research searches: cancellation reporting, phase timing,
per-stage aggregation, memory/message measurements, and diagnostic persistence.
These diagnostics explain research execution; they are not financial evidence or
trading authority.

**What to build:** Make bounded-search diagnostics describe the execution that
actually occurred, remain bounded across stages, and distinguish coordinator
activity from removable end-to-end wall time so future optimization decisions are
based on honest evidence.

**Blocked by:** 97 — Preserve terminal search cancellation consistency; 98 —
Repair dead search-worker recovery and failure attribution.

**Status:** resolved

## Why this ticket exists

The Ticket 95 optimization is retained by its controlled end-to-end comparison,
not by the absolute phase-attribution figures. An independent review found four
diagnostic/observability concerns that should be verified after the lifecycle and
worker-recovery repairs land:

- production cancellation hard-terminates workers, while some cooperative
  child-cancellation branches and fake-result tests may not describe a reachable
  production path;
- the exclusive wall partition is mathematically complete but attributes
  overlapping worker replay time to whichever coordinator category is active, so
  it must not be presented as independently removable wall time;
- staged process diagnostics may omit a process summary, copy cumulative timing
  collections into each stage, retain only the last stage's high-water values, or
  aggregate message bytes with the wrong operation; and
- failed-trial handling may perform redundant durable diagnostic writes and miss
  a cancellation-state check performed by the completed-trial path.

This ticket verifies and corrects those claims as one bounded diagnostics slice.
It must not introduce a second performance optimization or reinterpret Ticket
95's economic-equivalence evidence.

## Required behaviour

- Cancellation diagnostics and tests represent the production path actually
  used: hard termination and cleanup, or a deliberately implemented cooperative
  path with a proven bound. Unreachable behavior is not reported as exercised.
- Wall partitions remain exhaustive and non-overlapping, but their schema and
  documentation distinguish coordinator attribution from causal/removable
  end-to-end cost.
- Per-trial elapsed measurements state which queue, dispatch, worker, pipe-wait,
  receipt, and coordinator-processing intervals they include or exclude.
- Memory diagnostics distinguish aggregate process-tree peak, per-process
  lifetime peak, and per-trial values; a reused worker's historical peak is not
  mislabeled as a trial-local measurement.
- Every staged phase retains its own bounded diagnostics once, while job-level
  counters and high-water values aggregate across all stages with the correct
  sum/max semantics.
- Diagnostic mode may retain detailed wall intervals; normal execution does not
  persist unbounded interval lists or repeated cumulative copies.
- Completed and failed trial paths perform only the durable writes required for
  correct lease, cancellation, artifact, and final diagnostic state.
- Diagnostics remain explicitly non-identity-bearing and cannot change economic
  outputs, artifacts, gates, ranking, finalists, or terminal lifecycle outcomes.

## Acceptance criteria

- [x] Each reported concern is reproduced or disproved against the integrated
      Ticket 97/98 behavior before code is changed; disproved claims are recorded
      rather than forced into scope.
- [x] Tests prove the wall partition exactly covers its declared window without
      overlap and that its labels do not claim causal speedup or independent
      removability.
- [x] Production cancellation tests exercise the same path used by the real pool;
      dead fake-only branches are removed, documented, or made intentionally
      reachable with bounded behavior.
- [x] Job-level process diagnostics exist for staged execution and aggregate
      memory high-water, message bytes, worker counts, and timing summaries across
      stages according to documented definitions.
- [x] Per-stage diagnostics contain stage-local deltas rather than cumulative
      copies; normal-mode persistence stays bounded as trial and stage counts grow.
- [x] Message-byte, memory, elapsed-time, and process-tree metrics have tested,
      unambiguous units and aggregation rules.
- [x] Failed-trial handling produces the same final durable diagnostics with no
      redundant intermediate write and cannot write after cancellation or lease
      loss.
- [x] Capture-on and capture-off runs produce identical trial/execution
      identities, artifact identities and normalized evidence, ranking, durable
      counters, and terminal states.
- [x] A focused staged-search comparison records diagnostic payload size and
      write count by stage and confirms that normal-mode growth is bounded by the
      declared summary contract.
- [x] The Ticket 95 report remains historically accurate: its retained 34.808%
      end-to-end improvement is not rewritten as proof that any one diagnostic
      category was independently removable.

## Implementation constraints

- Land Tickets 97 and 98 first so this ticket observes corrected cancellation and
  worker-failure semantics and avoids overlapping edits.
- Prefer correction or removal of misleading fields over adding more telemetry.
- Do not retain raw interval lists in normal production-path jobs.
- Do not optimize status reads, heartbeat frequency, SQLite connection reuse,
  progress-message frequency, or pool scheduling here. Those remain measurement
  hypotheses requiring a separate ticket and controlled baseline.

## Required verification

- Run the focused phase-timing, Ticket 95 diagnostics, staged-search,
  process-pool cancellation/failure, and durable lifecycle modules.
- Add property/behavior tests for partition completeness, stage-local aggregation,
  cross-stage high-water aggregation, bounded persistence, and capture-mode
  identity neutrality.
- Record diagnostic payload bytes and durable write counts for a small declared
  staged workload; reduced-scale evidence must be labelled as such.
- Use the situation-aware verifier only if proportionate. Do not run the complete
  historical gate merely to close this observability ticket.

## Non-goals

- Do not pursue the unmeasured status-only poll, progress batching, round-robin
  message scan, persistent SQLite connection, or long-lived worker-pool ideas.
- Do not change canonical replay, search generation, evidence construction,
  ranking, search admission, or workstation capacity limits.
- Do not rerun the expensive Ticket 95 512-trial controlled comparison unless a
  changed acceptance criterion demonstrably requires it.
- Do not make profitability, Paper, Testnet, live, or promotion-readiness claims.

## Agent, branch, commit, and completion

- Integration base: `codex/regime-aware-research-studio-migration` with Tickets
  97 and 98 merged
- Feature branch: `codex/ticket-99-truthful-search-diagnostics`
- Required commit message: `fix(research): make search diagnostics truthful`

Use only `usam.sersultanov@gmail.com` for author and committer identity. Append an
evidence-backed `## Answer`, mark the ticket resolved only after the focused
behavior and boundedness evidence passes, and report exact tests, measurements,
warnings, remaining risks, commit SHA, and merge status.

## Answer

Resolved on `codex/ticket-99-truthful-search-diagnostics`, based on integration
commit `04694c33` containing merged Tickets 97 and 98.

Confirmed and disproved findings:

- **Disproved:** the real `BoundedProcessPool` cancellation path reports
  cancellation at the pool level, hard-terminates/cleans up workers, and returns
  no child `CANCELLED` results. The child-result branch remains documented as a
  defensive path for injected pool implementations.
- **Confirmed:** exclusive wall categories prioritize coordinator intervals over
  overlapping worker replay. They still cover the full declared window without
  overlap, but are now marked attribution-only and not causal/removable cost.
- **Confirmed:** staged summaries omitted job-level process facts, kept only
  last-batch process diagnostics, maxed message bytes, and copied cumulative
  trial timing maps into phase diagnostics. Process message bytes now sum;
  memory and worker high-water values use max; batch time and partition totals
  sum across stages; stage summaries omit nested trial timing collections.
- **Confirmed:** a reused worker's working-set peak was not trial-local, and the
  process result elapsed value excluded transport/queue intervals without
  declaring that scope. Diagnostics now label process-lifetime memory, leave
  process-tree/per-trial values explicitly unmeasured, and identify included and
  excluded elapsed intervals.
- **Confirmed:** a failed process trial wrote diagnostic state twice. The
  redundant intermediate write was removed. Completed and failed seal paths
  stop before diagnostic writes after cancellation. A separate race test showed
  that cancellation could arrive after the seal check but before the diagnostic
  update; the store now rejects `CANCELLING` atomically. Stale lease owners are
  also rejected without a SQL update.

The reduced staged service-path fixture (three trials across two stages, with
an injected failure-only process pool) measured 7,299 bytes / 29 SQL writes for
BROAD_EXPLORATION and 5,968 bytes / 20 writes for LOCAL_REFINEMENT at their
durable diagnostic checkpoints. Counts include the SQL DML issued during each
stage batch, trial sealing/diagnostic persistence, summary checkpoint, and
terminal finalization. Each stage retains one compact process summary; neither
contains the per-trial timing map, and normal mode records no raw wall intervals.

Capture-on/off comparison runs the actual durable search service twice with a
deterministic injected executor and two native-interval trials with distinct
returns. Both trials appear in the non-empty ranked result, and the runs have
identical job/trial/execution and artifact identities, normalized result
summaries, ranking, counters, and terminal states. Only the opt-in wall
interval diagnostics differ.

Focused verification passed: Ticket 99 diagnostics (10 tests), Ticket 86 phase
timings plus Ticket 95 diagnostics (13 passed, 1 skipped), Ticket 76 process
pool (11 tests), Tickets 97 and 98 lifecycle/recovery (17 tests), and two
Ticket 64 lifecycle cases. The cancellation-after-seal test failed before the
store guard and passed after it. Ruff lint and `git diff --check` passed. The
Ticket 95 report preserves the historical 34.808% end-to-end improvement and
now describes exclusive categories as attribution rather than removable time;
the 512-trial comparison was not rerun.

Known compatibility warnings remain: Ticket 64/78 staged fixtures can fail
before reaching execution because their reviewed-plan identity or workstation
capacity no longer matches the current integration base. These admission gates
were not weakened. Existing Pydantic schema-shadow and FastAPI/Starlette/httpx
deprecation warnings also remain. Feature commit `5b04b771` was fast-forwarded
into `codex/regime-aware-research-studio-migration`. The local merge has not
been pushed.
