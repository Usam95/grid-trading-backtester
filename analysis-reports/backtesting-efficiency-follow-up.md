# Backtesting efficiency follow-up

Date: 2026-09-27

## Outcome

Tickets 69–93 removed several major costs, but the current source still leaves
material work in preprocessing, evidence construction, and Windows process
orchestration. The strongest next changes are:

1. make regime and rolling-range preprocessing scale linearly (or near-linearly)
   with admitted bars;
2. measure total process-tree memory and process-local cache effectiveness;
3. retain a worker session across staged-search phases and route trials by
   preprocessing identity;
4. produce compact discovery artifacts and full section artifacts only at the
   declared finalist boundary; and
5. remove repeated engine input/interval work from every trial.

One local XRPEUR helper also has an evidence-identity defect: its 5-minute
resampled candles retain the source 1-minute dataset and range identities. Its
5-minute outputs should not be admitted as canonical Research V2 evidence until
they receive a distinct resampling contract and series identity.

This is a source review. No new performance benchmark was run. Existing timing
figures remain workstation- and workload-bound, and the existing capacity report
uses a deterministic synthetic archive rather than the Binance production
archive ([capacity report](research-capacity-qualification.md#limits-and-caveats)).

## What Tickets 69–93 already cover

- Ticket 69 made transition evaluation linear; it did not change the indicator
  and rolling-range preprocessing loops described below
  ([Ticket 69](../.scratch/grid-trading-mvp-implementation/issues/69-evaluate-regime-transitions-in-linear-time.md#required-behaviour)).
- Ticket 75 added exact, process-local raw/preprocessing/result reuse
  ([Ticket 75](../.scratch/grid-trading-mvp-implementation/issues/75-reuse-preprocessing-and-exact-trial-results.md#required-behaviour)).
- Ticket 76 added a Windows `spawn` process pool with two workers by default and
  a hard maximum of eight
  ([limits](../gridlab-studio/backend/research_search_parallel.py#L48),
  [spawn](../gridlab-studio/backend/research_search_parallel.py#L621)).
- Tickets 85–89 removed tracing overhead, preserved phase timings, compacted
  regime evidence, built artifacts section-first, and evaluated the compiled
  adapter. They did not add preprocessing affinity, cross-stage worker reuse, or
  aggregate process-tree memory measurement.
- Ticket 92 correctly keeps the 10,000-canonical-replay workload unqualified.
  The measured 512-trial, 90-day family took 842.28 seconds with eight workers,
  close to its 900-second target
  ([report](research-capacity-qualification.md#measured-evidence)).

## Evidence-backed gaps

### 1. Preprocessing has window-dependent work and unbounded temporary histories

`classify_regime_snapshots` retains every fast EMA and ATR percentage in growing
lists. For every bar it slices the volatility tail and scans that slice to count
values less than or equal to the current value
([loop](../gridlab/src/gridlab/indicators/regime.py#L69),
[window](../gridlab/src/gridlab/indicators/regime.py#L149),
[rank scan](../gridlab/src/gridlab/indicators/regime.py#L334)). This is
`O(bars × volatility_window)` work and `O(bars)` auxiliary history.

Range preparation has the same shape: it retains all closes, creates
`closes[-lookback:]`, then scans that slice with `min` and `max` for every bar
([range loop](../gridlab-studio/backend/gridlab_runs.py#L1001)). This is
`O(bars × range_lookback)` and it runs even when the effective range policy is
ATR. Both window fields have lower-bound validation but no reviewed maximum
([indicator validation](../gridlab/src/gridlab/config/regime.py#L103),
[range validation](../gridlab/src/gridlab/config/regime.py#L228)). A legal large
window can therefore consume far more work than the bar-count admission limit
alone suggests.

**Improvement:** use exact monotonic deques for rolling low/high; use a bounded,
exact rolling-rank structure for volatility percentile; and replace full EMA and
volatility histories with bounded buffers. Preserve the current `<=` tie rule,
past-only semantics, warm-up behavior, missing-value behavior, states, reasons,
and fingerprints with differential tests against the current implementation.
Skip rolling extrema entirely for ATR range policy. Add operation-count scaling
guards across both bars and admitted window sizes.

**Risk:** high correctness sensitivity. A faster approximate percentile would
change regime decisions and is not an acceptable substitute.

### 2. The preprocessing cache is too coarse and is duplicated per spawned process

The preprocessing identity includes every classifier input plus range lookback
([identity](../gridlab-studio/backend/research_cache.py#L148)). Threshold-only
changes therefore miss the same cache that owns EMA/RSI/ADX/ATR numerical work,
even though the numeric traces depend mainly on periods/windows and the final
state classification depends on thresholds and hysteresis. The safe optimization
is a layered cache: raw OHLCV, numeric indicator traces, regime classification,
and rolling extrema, each with its own complete identity.

The LRU is process-global rather than cross-process and defaults to 64 MiB for
raw arrays, prepared arrays, and trial references together
([cache](../gridlab-studio/backend/research_cache.py#L275)). Preparation creates a
second full candle tuple with per-candle extras
([prepared candles](../gridlab-studio/backend/gridlab_runs.py#L1001)). An entry
larger than the cache limit is inserted and then evicted by the same loop
([eviction](../gridlab-studio/backend/research_cache.py#L321)); Windows `spawn`
also gives each worker its own copy. This can turn the advertised warm path into
repeated archive loads and preprocessing without a visible admission error.

**Improvement:** add per-identity and per-worker counters for archive loads,
numeric-trace builds, classifications, extrema builds, hits, misses, evictions,
oversized-entry bypasses, and bytes. Split cache budgets by namespace and size
them from the admitted workload. Do not share stateful strategy, ledger, order,
or engine objects.

### 3. The scheduler has no locality, and staged search discards warmed workers

Tasks remain in one ordinal FIFO and go to the next idle slot
([queue](../gridlab-studio/backend/research_search_parallel.py#L779),
[dispatch](../gridlab-studio/backend/research_search_parallel.py#L788)). This
preserves output determinism, but it does not keep equal preprocessing identities
on one worker. The same trace can be built once in several workers.

Staged search calls `_execute_parallel_trials` separately after each new stage
is generated ([stage loop](../gridlab-studio/backend/research_search_service.py#L1799)).
Each call constructs a pool
([construction](../gridlab-studio/backend/research_search_service.py#L1023)), and
`run()` shuts it down when the batch ends
([shutdown](../gridlab-studio/backend/research_search_parallel.py#L858)). Broad,
refinement, and finalist stages therefore pay Windows spawn/context warm-up
again and cannot reuse process-local preprocessing across stages. The staged
aggregator also drops `worker_cache_diagnostics`
([aggregation](../gridlab-studio/backend/research_search_service.py#L1837)), so
the lost reuse is not currently measurable from the final job.

**Improvement:** first preserve per-stage, per-worker cache and pool-startup
diagnostics. Then keep one coordinator-owned pool session across stage barriers
and route each preprocessing identity consistently to a worker, while retaining
ordinal-based durable state and final ranking. Use bounded work stealing only
when an affinity queue would leave a worker idle.

**Risk:** medium/high. Persistent workers must retain Ticket 76 crash retry,
cancellation, staging cleanup, lease loss, and restart behavior. Affinity can
reduce load balance when one preprocessing group contains slower configurations.

### 4. Parallel memory evidence is not total pool memory

The pool reports the maximum peak reported by any one worker, not simultaneous
coordinator-plus-worker memory
([aggregation](../gridlab-studio/backend/research_search_parallel.py#L830)). The
capacity report's 613 MB figure for the eight-worker family therefore cannot
establish the total RAM required by that family. Worker selection is based only
on CPU count and configured bounds
([worker count](../gridlab-studio/backend/research_search_parallel.py#L52)). The
normal application path passes no worker override
([app dispatch](../gridlab-studio/backend/app.py#L392)), so it uses two workers,
while the 512-trial qualification used eight.

**Improvement:** sample total process-tree RSS/commit at the same instant, record
coordinator and each worker separately, and report both peak individual and peak
aggregate memory. Use those results to define backend-owned worker profiles for
range length and preprocessing footprint. Persist the chosen profile and reason
in the reviewed plan; keep the maximum at eight until requalified.

### 5. Discovery trials still build full evidence and all artifact sections

Every canonical worker calls the full evidence producer and then
`build_artifact_record`
([worker](../gridlab-studio/backend/research_search_parallel.py#L382)). The builder
compresses all seven artifact sections for every trial
([section list](../gridlab-studio/backend/research_artifacts.py#L34),
[builder](../gridlab-studio/backend/research_artifacts.py#L594)), even though the
staged contract distinguishes discovery/refinement evidence from complete
finalist evidence. Ticket 88 improved construction order, but it did not reduce
which sections discovery trials create.

**Improvement:** define a versioned discovery artifact containing the exact
inputs needed for hard gates, ranking, identity, audit, and replay reproduction.
Build full `grid_and_trades`, regime detail, robustness, and comparison sections
only for finalists. Keep an immutable outcome for every trial and force a full
canonical finalist replay before candidate eligibility.

**Risk:** high research-integrity sensitivity. The discovery artifact needs its
own evidence-schema/stage identity, and cache reuse must never substitute it for
full finalist evidence.

### 6. Each replay repeats input and interval work

The engine copies the cached candle sequence into a new list for every run
([materialization](../gridlab/src/gridlab/engine/engine.py#L185)). At finalization
it builds all adjacent timestamp deltas and sorts them to infer periods per year
([inference](../gridlab/src/gridlab/engine/engine.py#L891)). Dataset/range/interval
identity is already fixed before trial execution, so these are candidates for
immutable prepared metadata shared by exact-input trials.

**Improvement:** let the engine consume an immutable sequence without allocating
another list, and bind an exact interval/annualization value to prepared market
data. Preserve the current median-delta result for irregular datasets and prove
economic/metric parity.

### 7. Local 5-minute XRPEUR artifacts reuse 1-minute identities

The local sweep helper resamples groups of five source candles
([resampling](../tools/run_xrpeur_1000_sweep.py#L151)) but passes the unchanged
source `dataset_identity` and `range_identity` into every request and worker task
([request](../tools/run_xrpeur_1000_sweep.py#L297),
[task](../tools/run_xrpeur_1000_sweep.py#L450)). The report labels the replay
interval, but the canonical identities still name the 1-minute source
([report payload](../tools/run_xrpeur_1000_sweep.py#L501)). Ticket 46 already
established the correct rule: a resampled sequence gets its own contract,
sequence identity, and dataset identity
([contract](../gridlab-studio/backend/panel_robustness_jobs.py#L296)).

**Improvement:** treat this as a research-integrity fix before performance work:
create a content-identified 1m-to-5m contract covering bucket alignment, OHLCV
aggregation, partial buckets, gaps, source manifests, and resulting sequence.
Regenerate affected artifacts after the fix. This helper is outside the durable
Research V2 path; moving a production archive campaign into that path should
retain the same identity rule.

## Prioritized implementation sequence

| Priority | Work item | Depends on | Acceptance evidence |
|---|---|---|---|
| P0 | Correct the XRPEUR 5-minute dataset/range identity | none | 1m and 5m identities differ; identical 5m inputs reproduce; gap/partial-bucket tests pass |
| P1 | Measure aggregate process memory and worker-cache locality on the real production archive | current timing seam | simultaneous process-tree memory; per-stage/per-worker cache counters; 1/2/4/8-worker comparison |
| P1 | Make preprocessing exact and linear/near-linear | measurement can run in parallel | differential parity plus bar/window scaling guards; bounded auxiliary histories |
| P1 | Add discovery-level artifacts with full finalist replay | Tickets 78 and 88 contracts | every trial auditable; discovery cannot satisfy finalist/candidate gates; artifact time/bytes reported |
| P2 | Keep staged workers alive and schedule by preprocessing identity | cache diagnostics | fewer pool starts/archive loads/trace builds with invariant results and fault behavior |
| P2 | Add capacity-calibrated worker profiles | aggregate-memory qualification | selected profile is persisted; resource limits enforced before execution |
| P2 | Reuse immutable engine input and annualization metadata | prepared-data contract | no per-trial list copy/sort; exact metrics and fingerprints unchanged |
| P3, speculative | Use read-only columnar/memory-mapped arrays across workers | aggregate memory still proves limiting | Windows spawn-safe lifecycle, identity validation, cleanup, and parity |

Shared memory should remain conditional. The current source proves duplication,
but it does not yet prove that a memory-mapped representation is worth its
complexity after cache locality, compact discovery evidence, and bounded
preprocessing are fixed.
