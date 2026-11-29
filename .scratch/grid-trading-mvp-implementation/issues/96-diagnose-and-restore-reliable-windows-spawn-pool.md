# 96 — Diagnose and restore reliable Windows spawn-pool execution

**Type:** defect / verification infrastructure

**Status:** resolved

**What to build:** Determine whether the `BoundedProcessPool` spawn failures
(`WinError 6` on worker queue semaphores, blocked coordinator dispatch, and
stalled or hung runs) are a repository defect, a Windows host, terminal,
IDE-agent, or sandbox limitation, or both. Restore reliable spawn-pool execution
so that research-search workers can run at 2, 4, and 8 workers, and fail in a
bounded way instead of hanging. This ticket does not implement research
performance optimizations.

**Blocked by:** None.

**Blocks:** 95 — the one permitted instrumented 512-trial baseline cannot run
until this pool is reliable.

## Evidence so far

Environment: Windows, CPython 3.12.10, repo venv, spawn context, PowerShell
tool host (IDE-agent/terminal).

1. A stdlib-only spawn probe (per-slot `Queue(maxsize=1)`, shared result queue,
   trivial integer tasks) passed at 2, 4, and 8 workers with 64 tasks each, with
   no handle errors and no hangs.
2. The same stdlib probe passed at 4 workers when the child imported
   `backend.research_search_parallel`, and when the payload was the repository's
   `SearchWorkerTask` dataclass, in a clean run.
3. `BoundedProcessPool` with a trivial worker in a module that imports nothing
   heavy: 2 workers completed 32/32 in 3.2 s; 4 workers hung. A state snapshot
   at the hang showed slots 0 and 3 dead with exit code 1 while holding a task,
   and the coordinator main thread blocked in `task_queue.put(task)` (no timeout)
   for a maxsize-1 queue whose consumer had died.
4. Dead-child traceback, identical across failed runs: child
   `research_search_parallel.py:491` `task_queue.get()` then
   `queues.py:104` `self._sem.release()` raised `OSError: [WinError 6] invalid handle`.
5. Failures are intermittent, not deterministic: an identical dataclass-payload
   stdlib probe that hung in one run passed in the next.
6. Cleanup defect observed: a parent that exits or is stopped leaves spawn
   children alive, and they keep inherited stdout pipes open, so tool
   invocations appear to hang.

## Findings

Classification: **both**. Repository defects were confirmed and fixed in the
working tree. The pre-reboot startup failures were a Windows host limitation;
the post-reboot workstation evidence is stable.

### Repository defects (fixed and verified in the working tree)

1. **Unbounded blocking dispatch.** The coordinator called `task_queue.put(task)`
   with no timeout on a maxsize-1 queue. A child that died after taking a task
   left the queue unread, so the coordinator main thread blocked forever. Observed
   in a state snapshot: slots dead with exit 1 while the main thread sat in
   `queues.py put`.
2. **Semaphore-based transport.** Per-slot `Queue(maxsize=1)`, a shared result
   `Queue`, and an `Event` all rest on multiprocessing semaphores. Children failed
   with `OSError: [WinError 6]` at `_sem.release()` right after `get()`.
3. **No child-side exit on coordinator loss.** Children blocked on queue `get`
   forever once the coordinator vanished, leaving orphan processes.

The fix replaces the transport with one duplex `Pipe` per slot. The coordinator
waits with `multiprocessing.connection.wait` on pipes plus process sentinels, so a
dead child is detected rather than waited on. Dispatch goes only to children that
have sent `ready`. Cancellation is a pipe message, read by the child's
`cancel_signal.is_set()`. A dead child's already-sent result is drained before
any crash decision. A startup deadline (`WORKER_STARTUP_TIMEOUT_SECONDS`) bounds a
child that never reports ready. Children exit on EOF from a lost coordinator.

### Host limitation observed before reboot (not repairable by repository code)

- The Windows event log shows repeated `python.exe` crashes with exception
  `0xC000070A` in `ntdll.dll`, offset `0xc0ae4`.
- `import pandas` (pandas 3.0.3, matching `uv.lock`) crashes natively on the venv
  and base interpreter. It failed 4/4 at one point and about 64% of attempts
  overall. `numpy`, `numba`, and `pyarrow` import cleanly.
- A captured fatal trace shows `Windows fatal exception: code 0x8007000e`
  (out of memory) inside `platform._wmi_query`, called by `pandas/compat/_constants`
  at import. The system held about 206k handles.
- The crash occurs before the pool starts (no run marker), without any
  multiprocessing involved, and `-c "import pandas"` reproduces it.
- Thread-count environment variables did not prevent it.

After the workstation reboot, eight repeated `platform.machine()` probes returned
`AMD64` and eight repeated base-interpreter `import pandas` probes returned
version `3.0.3`. The final reliability matrix completed without an import-stage
failure, so the pre-reboot host condition is not present in the evidence below.
This resolves the ticket on the declared workstation; it does not claim that
the underlying Windows/WMI failure is impossible on a future host state.

### Reliability evidence

- Stdlib-only spawn probe at 2, 4, and 8 workers: passed in every run it completed.
- Import-aware reliability driver (`pool_trace`, counting only runs that reached
  the pool): with the new transport, 3/3 runs passed at 2, 3/3 at 4, and 3/3 at
  8 workers (64 trials each). Zero hangs, zero crashes after the pool started.
  Import-stage failures before the pool started were 16 of 25 attempts, classified
  as host failures.
- Post-reboot reliability probe: three runs each at 2, 4, and 8 workers completed
  all 64/64 trials with deterministic ordinal ordering and zero active workers
  after shutdown. The final process snapshot showed 308 processes, 161,225
  handles, and no remaining Python processes.
- Ticket 76 (11 test cases, all parametrizations), Ticket 81 dead-worker test, and
  Ticket 85 worker-tracing module (9 tests): each exit code 0 with all cases
  reported in the current working tree. Each run emitted the host
  `platform._wmi_query` fatal dump on stderr, but the process exit was 0.

## Status and next step

Ticket 96 is **resolved**. The acceptance criterion "reliable 2-, 4-, and
8-worker execution" is met across the repeated post-reboot matrix, and the
required interpreter/import checks are stable. Ticket 95 is unblocked after this
resolution, but its instrumented baseline was not resumed or rerun here.

The working tree also contains pre-existing Ticket 95 changes, the Ticket 96 pool
transport, and an adapted Ticket 81 test (`_result_queue` internals replaced with
pipe-based `_next_message`). Ticket 95-owned changes remain outside this ticket's
scope.

## Acceptance criteria

- [x] Repository-versus-host attribution recorded with worker exit codes,
  exceptions, handle and semaphore context, queue state, timeouts, and cleanup.
- [x] Reliable 2-, 4-, and 8-worker execution across the repeated post-reboot
  matrix, with the prior host import failures absent from the final evidence.
- [x] Dead-worker and cancellation paths fail boundedly: the coordinator never
  blocks indefinitely on a dead child's pipe, and children exit when the
  coordinator is gone. Startup-stall deadline added.
- [x] Ticket 76 spawn, cancellation, retry, and worker-failure regressions pass
  (11/11), with the Ticket 81 and 85 pool regressions also passing.
- [x] No research-performance optimization introduced.

## Scope

- Owned: `gridlab-studio/backend/research_search_parallel.py` (pool transport and
  bounded cleanup), `gridlab-studio/tests/test_ticket81_capacity_studio_readiness.py`
  (pool-internals test adapted to the pipe transport), and this ticket.
- Not owned: Ticket 95 instrumentation and reports, `research_search_service.py`,
  and unrelated dirty files.

## Comments

- Ticket 95's instrumented 512-trial baseline attempts failed in this pool
  (see Ticket 95 comments). This ticket exists to resolve that blocker.

## Answer

Resolved on `codex/ticket-95-bounded-search-profile` after the workstation
reboot.

- Replaced the semaphore-backed per-worker queues, shared result queue, and
  cancellation event with one duplex pipe per worker. The coordinator now waits
  on pipes and process sentinels, dispatches only after an explicit `ready`
  message, drains a result that races with child exit, detects broken pipes and
  startup stalls, retries or fails boundedly, and closes or terminates every
  child during cleanup. Children exit when the coordinator closes its pipe.
- Added permanent transport regressions for sentinel/result races, deterministic
  cancellation ordering, partial startup cleanup, repeated child startup
  failure, coordinator loss, and uncooperative-worker shutdown.
- Post-reboot evidence passed: eight `platform.machine()` probes returned
  `AMD64`, eight base-interpreter pandas imports returned `3.0.3`, and three
  64-trial runs at each of 2, 4, and 8 workers completed with deterministic
  ordinal results and no active workers after shutdown.
- Focused verification passed: Ticket 76 (11 tests), the Ticket 81 transport
  subset (7 tests), Ticket 85 (9 tests), Ruff, and `git diff --check`.
- The full Ticket 81 module still has one pre-existing cache-family identity
  failure in the service/cache path; that path was not changed here. Ticket 95's
  512-trial baseline and the complete repository gate were not run.
