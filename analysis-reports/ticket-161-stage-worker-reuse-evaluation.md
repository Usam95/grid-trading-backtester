# Ticket 161 — Search stage worker reuse evaluation

## Decision

Use one bounded process pool for the active lifetime of a staged Search
coordinator call. The measured process restart, compiled cold-start, and prepared
data costs are material, while normalized evidence identities stayed exact and
worker cleanup remained bounded. The pool closes when the coordinator returns,
raises, or observes cancellation.

This is a local synthetic lifecycle result. It does not qualify current Search
capacity, submit a durable Search job, or provide economic evidence.

## Workload and method

- Environment: Windows 11, Python 3.12.10, 16 logical CPUs.
- Synthetic verified archive: one SOLEUR 1-minute partition with 64 bars.
- Two workers; two trials in each of BROAD_EXPLORATION,
  LOCAL_REFINEMENT, and FINALIST_REPLAY.
- Two crossover replicates: per-stage pools then job-scoped reuse, followed by
  job-scoped reuse then per-stage pools. This produced 12 canonical trial
  replays per strategy (24 total).
- Both paths called the production BoundedProcessPool and canonical trial
  worker. The reuse path retained processes only between stage calls and closed
  the pool at the end of each run.
- A fixed snapshot time removed retrieval-time variation. No Search service
  admission or durable job was involved.

## Results

| Measurement | Separate pool per stage | One job-scoped pool |
|---|---:|---:|
| Median total wall time per 3-stage run | 25.619 s | 9.371 s |
| Total wall time, replicate 1 / 2 | 23.955 / 27.282 s | 8.956 / 9.786 s |
| Process starts per replicate | 6 | 2 |
| Sum of worker-ready intervals per run, median | 34.272 s | 9.478 s |
| Sum of Process.start() calls per run, median | 0.235 s | 0.069 s |
| Prepared archive loads / normalization passes | 12 / 12 | 4 / 4 |
| Prepared indicator-cache hits | 0 | 8 |
| Data-preparation phase total | 0.550 s | 0.178 s |
| Compiled cold-start total | 16.455 s | 8.163 s |
| Compiled warm-replay total | 1.751 s | 1.748 s |
| Task-send dispatch median | 130.55 µs | 124.05 µs |
| Pool cleanup time per run | 2.238 / 2.303 s across 3 pools | 0.816 / 0.851 s for final close |

The median total wall time fell by 63.4%. Stage medians were:

| Stage | Separate pools | Job-scoped reuse |
|---|---:|---:|
| Broad exploration | 7.167 s | 5.289 s |
| Local refinement | 9.619 s | 2.420 s |
| Finalist replay | 8.393 s | 0.390 s |

The warm replay totals and task-send dispatch remained similar. Most of the
observed savings came from reusing prepared data and compiled state: the
per-trial median data-preparation phase fell from 43.75 ms to 1.64 ms, and the
reuse run needed four archive loads rather than twelve. Compiled cold-start
time was roughly halved across the two replicates.

Both replicates produced identical outputs for all six trials. The comparison
checked dataset and range identity, configuration and engine-configuration
identity, execution identity, normalized evidence SHA-256, result IDs and
digests, and artifact IDs and digests. There were no differences.

## Lifecycle verification

The focused lifecycle tests prove that:

- stage calls reuse the same live worker and preserve normalized identity;
- cancellation after a completed stage closes retained workers within the
  five-second test bound;
- an idle worker that dies between stages is replaced before the next dispatch;
- a worker that crashes during a task is retried and the replacement remains
  reusable; and
- the staged coordinator closes its pool even when the coordinator body raises.

Workers exist only during one active coordinator call. A coordinator restart
creates a new pool and continues to rely on the existing durable job/trial
checkpoint and recovery behavior. This evaluation did not measure restart
checkpoint overhead.

## Limits

The 64-bar, two-worker, two-replicate fixture is intentionally bounded. Its
timings are not a production workload projection and do not qualify Search
capacity. Research completion still does not imply profitable strategy
behavior or Paper, Testnet, or live authority. Fresh production Search remains
fail-closed pending Ticket 163's separate capacity qualification.

The evaluator records synthetic task build identifiers. The normalized result
and artifact identities are compared exactly between strategies, but the
fixture is not a production job identity.

## Evidence files

- Machine-readable measurements:
  [ticket-161-stage-worker-reuse-evaluation.json](ticket-161-stage-worker-reuse-evaluation.json)
- Source revision field in that report: 58a4941 (the current main baseline
  before the Ticket 161 worktree changes).
- SHA-256 identities for the measured source files:

| File | SHA-256 |
|---|---|
| gridlab-studio/backend/research_search_parallel.py | 2b8f42a2ab6919ad629600dcf76621f9432cbb7da6572048b21e7d81bf55885f |
| gridlab-studio/backend/research_search_service.py | 82fb93cd6ad0561dcf0b1fa243a5aa8fe8d7f7508701c4e277879a3fa1121738 |
| gridlab/src/gridlab/engine/compiled.py | fda7f6a4314440e11016b2c0d7ea9ff9024b18bd3eaf5d285ff6cf3d45816a8e |
| gridlab/src/gridlab/engine/engine.py | f9be955c65e6132875cda601d2367817403bdf1263d38329f7c0fbf485820ccb |
| gridlab-studio/backend/research_timing.py | 63332611271605376cf9aa1fc46d045167d797a74e52ce15a16513aa8b8bea0a |
| tools/measure_ticket161_stage_worker_reuse.py | 55c21b90626da6c05dcc22cb7af6de4ba6d259c31d17956478c026576a2daa27 |
| gridlab-studio/tests/test_ticket161_stage_worker_reuse.py | cf80c9b0ab4e00096aafff58301a4ce6497be03f3d7e0ff9325cf0379353cbb0 |

## Focused verification

- python -m pytest -p no:cacheprovider
  gridlab-studio/tests/test_ticket161_stage_worker_reuse.py -q — 5 passed.
- Three focused Ticket 99 staged-diagnostics checks plus
  Ticket 97's service-cancellation process-path check — 4 passed.
- Ruff check with --no-cache on the changed Python files — all checks passed.

Both commands reported existing Pydantic schema-field shadowing warnings. The
staged-service checks also reported existing FastAPI/Starlette deprecation
warnings.
