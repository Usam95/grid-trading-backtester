# 85 — Remove production allocation-tracing overhead

**What to build:** Make normal heavy Studio research workers execute without
Python allocation tracing, while retaining an explicit bounded diagnostic mode.
Operators must continue to receive truthful process-memory diagnostics without
paying profiler overhead during ordinary selected-configuration or staged-search
execution.

**Blocked by:** None — can start immediately; Tickets 69–84 are complete on the
Research Studio integration branch.

**Status:** resolved

- [x] The behavior is range-independent for every backend-admissible strict
      replay range; 93,000 bars is only a regression benchmark, never a special
      case, threshold, or execution branch.
- [x] Normal heavy research workers do not enable `tracemalloc`; peak working
      set continues to come from the existing operating-system process-memory
      boundary.
- [x] Allocation tracing is available only through an explicit diagnostic mode
      whose activation and limitations are visible in operational diagnostics.
- [x] Diagnostic mode does not change submitted configuration, execution,
      evidence, artifact, or reuse identity.
- [x] A bounded representative 93,000-bar selected-configuration comparison demonstrates at
      least a threefold normal-worker speed improvement over traced execution,
      with identical economic fingerprints and hard-gate outcomes.
- [x] Focused tests cover every existing process-worker research job family,
      cancellation, worker failure/retry, and diagnostic-mode cleanup.
- [x] Verification remains focused: no archive download, historical Ticket
      69–81 matrix, full staged search, or full canonical capacity trial.

## Implementation contract

- Feature branch: `codex/ticket-85-disable-worker-tracemalloc`
- Commit message: `perf(studio): remove worker tracing overhead`
- Preserve the durable heavy-job admission boundary and bounded process pool;
  do not add a scheduler, store, or alternate execution path.

## Answer

Implemented on isolated branch `codex/ticket-85-disable-worker-tracemalloc`,
starting from `codex/regime-aware-research-studio-migration` at
`83dbb49f2a2e2d05e5000eaeb409b7249444c651`.

Normal `BoundedProcessPool` workers now leave `tracemalloc` disabled while the
existing OS peak-working-set measurement remains authoritative. An explicit
`diagnostic_mode=True` opt-in wraps the worker lifetime in allocation tracing,
reports traced-allocation high water, and always stops tracing on normal,
cancelled, failed, and crashed/retried paths. The diagnostic mode is carried
through selected-configuration and deterministic staged-search execution only;
it is not part of the submitted request, execution identity, evidence identity,
artifact identity, or reuse key. Operator status exposes the diagnostic mode,
metric boundary, traced peak, and profiler limitation through the existing
durable lifecycle metadata; no second store or scheduler was added.

Bounded 93,000-bar selected-configuration comparison (one canonical replay,
one worker per run):

- Normal: **14.488 s**; diagnostic/traced: **101.443 s**; **7.00×** normal-worker
  speedup.
- Both completed with identical economic fingerprint
  `sha256:6b2f1193cd8c21ef1bdd1cad0083b4f436b49e646075185ddaed6e1514961488`.
- The computed hard-gate payload was identical:
  `all_passed=true`, `provenance_computed=true`,
  `unverified_sections_empty=true`, and
  `required_evidence_sections_present=true`.
- The result used the actual canonical replay engine and derives its economic
  fingerprint and gate payload from that replay; the 93,000-bar input is only a
  regression point and is not referenced by production code.

Process-worker coverage is the shared `research_search` process family in both
selected-configuration and deterministic staged-search modes. The other six
heavy Studio families (`research`, `benchmarks`, `experiments`,
`panel_robustness`, `archive_sync`, and `gridlab_runs`) remain on their existing
thread workers and were not changed; the durable one-heavy-job admission
boundary remains intact.

Exact focused verification:

- `C:\Users\W4TV5V8\PROJECTS\Codex\backtester\.venv\Scripts\python.exe -m pytest gridlab-studio/tests/test_ticket85_worker_tracing.py -q -s --disable-warnings -rA` — **9 passed**, including normal-worker tracing refusal, explicit diagnostic identity parity, durable operator diagnostics, cancellation, failure, crash/retry cleanup, and the bounded comparison.
- Focused Ticket 64/76/81/82/83/84 regression modules — all tests passed after the one direct-call compatibility regression was fixed by defaulting the new coordinator flag to `False`; the failed Ticket 83 test was rerun in isolation and passed.
- `C:\Users\W4TV5V8\PROJECTS\Codex\backtester\.venv\Scripts\python.exe -m ruff check` over changed backend/test files — passed.
- `python tools/export_studio_openapi.py`, followed by `pnpm run contracts:generate` and `pnpm run typecheck` in both typed Studio frontends — passed; both checked-in OpenAPI and generated TypeScript contracts were refreshed.
- `git diff --cached --check` — passed.

Warnings: focused tests retain existing Pydantic field-shadowing and
FastAPI/Starlette/httpx deprecation warnings, and the PowerShell profile emits
its existing missing-Anaconda executable warning. Pytest required the approved
escalated invocation because the Windows temp ACL blocked the sandboxed child
processes. No archives were downloaded; no historical Ticket 69–81 matrix, full
staged search, full canonical capacity trial, or complete baseline gate was run.

Changed files:

- `gridlab-studio/backend/app.py`
- `gridlab-studio/backend/research_search_parallel.py`
- `gridlab-studio/backend/research_search_service.py`
- `gridlab-studio/backend/schemas.py`
- `gridlab-studio/backend/studio_runs.py`
- `gridlab-studio/frontend-research-v2/openapi.json`
- `gridlab-studio/frontend-research-v2/src/api/schema.d.ts`
- `gridlab-studio/frontend-typed/openapi.json`
- `gridlab-studio/frontend-typed/src/api/schema.d.ts`
- `gridlab-studio/tests/test_ticket85_worker_tracing.py`
- `.scratch/grid-trading-mvp-implementation/issues/85-remove-production-allocation-tracing-overhead.md`
- `.scratch/grid-trading-mvp-implementation/map.md`

Branch: `codex/ticket-85-disable-worker-tracemalloc`

Feature commit SHA: `9e567d9fc0d82fea9dcc5f2ce6398f0bf1a93b82`

The feature branch is not merged and is ready for integration.
