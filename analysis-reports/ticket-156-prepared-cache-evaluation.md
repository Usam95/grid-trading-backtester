# Ticket 156 — Prepared market cache evaluation

## Decision

The checksum-verified admitted BTCEUR input prepared in 0.240 seconds on the
first request and 0.002 seconds on the repeat, with one archive-load seam call,
one normalization pass, one indicator calculation, and identical prepared
output. That real input fit comfortably under the 64 MiB bound and did not
exercise eviction. Separately, the bounded 80,000-bar synthetic stress case
reproduced raw/prepared LRU churn: the second preparation took 18.489 seconds
and repeated archive-load and indicator work. Correct the lookup order and
calibrate cache byte estimates from both bounded memory observations below.
Keep the existing 32-entry and 64 MiB production bounds; do not pin job data or
raise the cache budget.

The measured fixture used a scaled 24 MiB cache bound to reproduce the same
raw-plus-prepared eviction relationship with 80,000 bars. This is not a direct
measurement of the default 64 MiB threshold. Its measured raw and prepared
estimate ratio implies the same eviction relationship at a larger default-limit
input, but the extrapolation is not presented as an observed production-range
result.

## Scope and method

- Audited revision: `ef6583ba4946ee6515bd9a1abcb58e7a6a359fff` (`main` after
  Ticket 155 integration).
- Pre-change SHA-256: `gridlab-studio/backend/research_cache.py`
  `7f68c6f97f9ff50031f06ee466235e19e49e839e99b1a5f0a7136b39beaaa2b7`;
  `gridlab-studio/backend/gridlab_runs.py`
  `084177529a0227a38363a5ea812655005d51c5c7bb47877323e2fb28838b47f4`.
- Dependency lock SHA-256:
  `3a24526ae121bdfeee27e6fe3b5d50fb543f13698b3d4736eaaf3175d691e9be`.
- Environment: Python `3.12.10`, Windows 11 `10.0.26300`, AMD64 Family 25
  Model 116, AuthenticAMD.
- The pre-change source checkout was Ticket 155 commit
  `762f54bc414596e8c3fa7c33d598fdfa7db3b077`; its tree matched main integration
  commit `ef6583ba4946ee6515bd9a1abcb58e7a6a359fff`. Ticket 156 changes were not
  present during either baseline measurement.
- The synthetic stress measurement below requested the same 80,000-bar,
  one-minute fixture twice through `_prepared_market_data`. Both requests used
  fixed synthetic dataset/range IDs, the same configuration, repository root,
  and prepared key. It is kept separate from the admitted-data measurement.
- The cache used the production `max_entries=32` with a diagnostic-scaled
  `max_bytes=25,165,824` (24 MiB). The fixture was chosen so the raw estimate
  plus prepared estimate exceeded that bound while the prepared estimate alone
  fit, exposing the insertion-order eviction case in a smaller bounded run.
- Preparation wall time uses `perf_counter`. `tracemalloc` started after the
  synthetic input list was built. It records Python allocations during
  preparation, not native allocations, process RSS, or the fixture list. Exact
  output identity hashes the key, snapshot, every prepared candle field and
  extra, and every indicator snapshot representation in deterministic order.

## Baseline repeated-request measurements

### Checksum-verified admitted input

The local admitted dataset
`093cb74b8567f0530d782c5de791778ec8f2783fb8e2567402355e15eb98721d` was read
with the canonical `load_manifested_candles` loader before the timed worker
calls. The loader validated the manifest checksum and dataset identity, the
official source archive and checksum evidence, the normalized Parquet checksum
and schema, the 1,440-row count, and the ordered candle-sequence fingerprint.
The manifest records BTCEUR Spot, 1-minute candles, the half-open UTC range
`2026-07-22T00:00:00Z` to `2026-07-23T00:00:00Z`, official Binance public
archive provenance, and zero gaps, duplicates, invalid rows, or out-of-order
rows.

The production-archive root had no `index.json` during this measurement. The
verified candle sequence was therefore connected to the deterministic
`_load_snapshot` worker seam from memory. This measures the real admitted
market input through cache preparation; it does not claim that this dataset was
selected from the synchronized production archive or that it is strict-replay
ready. Parquet/source verification and file I/O happened before the timed
calls, so the timings below are preparation timings rather than disk-load
latencies.

Identity evidence: manifest SHA-256
`3452ec1f46df5a959e52de4ad83a54b3d3d4512ed66478420d424d97dad531bc`, normalized
Parquet SHA-256
`d0e661a320e0d550b6afb0b9c2ecde854429fe94361e00e2ff6ae61b60c91bae`, candle
sequence SHA-256
`ccbf2724eecf11d3e6992a06aa0bb83ff36bf42368696fb31ddbb5acb3ba96a9`, and
range identity
`0dae451062e9076774d740defda83953e602f8713df23198f03431b9eba51eb7`.

| Observation | First request | Second request | After second request |
|---|---:|---:|---:|
| Preparation wall time | 0.239767 s | 0.002090 s | — |
| Archive-load seam calls | 1 | — | 1 total |
| Normalization passes | 1 | — | 1 total |
| Indicator calculations | 1 | — | 1 total |
| Raw misses / hits | 1 / 0 | 1 / 1 cumulative | — |
| Prepared indicator misses / hits | 1 / 0 | 1 / 1 cumulative | — |
| Estimated resident bytes | 507,710 | 507,710 | 507,710 |
| Evictions | 0 | 0 | 0 |
| Traced current allocation | 2,004,067 B | 2,004,779 B | — |
| Traced preparation peak | 2,033,453 B | 2,033,453 B | — |

Both requests used prepared key
`sha256:6ad62b907bddcdd4a06759d8ad88ac8a4b0fcc0d11ea7405e738a4dad51140fc` and
the same deterministic prepared-output SHA-256
`d74420f3949db0e6a16dce2245d9311943adaa1cac9e3bffcc5875b74d0aadc8`. The
second request returned the same prepared object. The first-request traced
current allocation was about `3.95×` the cache estimate. `tracemalloc` started
after the admitted manifest and candle list were loaded, so it describes Python
preparation allocations and excludes source reads, native allocations, and
process RSS. This input demonstrates a real repeat hit and a second-size memory
observation, but it is too small to reproduce cache eviction under the default
bound.

### Bounded synthetic eviction-stress measurements

| Observation | First request | Second request | After second request |
|---|---:|---:|---:|
| Preparation wall time | 17.299 s | 18.489 s | — |
| `archive_loads` | 1 | — | 2 cumulative |
| `normalization_passes` | 1 | — | 2 cumulative |
| `indicator_calculations` | 1 | — | 2 cumulative |
| `raw_misses` / `raw_hits` | 1 / 0 | 2 / 0 cumulative | — |
| `indicator_misses` / `indicator_hits` | 1 / 0 | 2 / 0 cumulative | — |
| Cache evictions | 1 | 3 cumulative | — |
| Cache entries | raw 0, prepared 1 | raw 0, prepared 1 | — |
| Estimated resident bytes | 23,040,217 | 23,040,217 | 23,040,217 |
| Traced current allocation delta | 92,286,369 B | 92,291,132 B | — |
| Traced preparation peak delta | 110,278,336 B | 110,283,395 B | — |

Each raw load estimated `5,120,217` bytes. The prepared entry estimated
`23,040,217` bytes, so raw plus prepared (`28,160,434` bytes) exceeded the
24 MiB diagnostic limit while the prepared estimate alone fit. Insertion of the
prepared entry first evicted raw. On the second request, the current code
reloaded raw; inserting it evicted the prepared entry before its key was
checked. The subsequent prepared lookup missed and recomputed indicators.

The traced current delta for one retained prepared entry was about `4.00×` its
cache estimate. Together with the `3.95×` ratio measured on the distinct
checksum-verified admitted input above, this supports a conservative fourfold
correction to the entry estimates across the two observed sizes. The peak while
raw and prepared construction overlapped was `110,278,336` bytes. These bounded
observations do not establish exact RSS or a universal object-size ratio; keep
the cache hard-bounded and treat the factor as a measured safety estimate, not
a memory guarantee.

Both requests used prepared key
`sha256:1400e87e72cca83395f8b28aabde96e0700e24f81f92125a3a9f393aa57b815f`.
Their deterministic prepared-output SHA-256 was
`9ec2858637a9dc202613ce4cab91a93daac08a2c755dd0a6e3f832246f49e3e1` for each
request; the outputs were exact matches despite duplicate work.

## Limits and result

A separate 200,000-bar attempt using the default cache limit did not finish
within a 90-second bounded window and was stopped before any production change;
it yielded no result and is excluded from the measurements above. The scaled
24 MiB result isolates the LRU ordering defect but does not claim that the
verified admitted 1,440-bar input evicted entries at the default bound,
default-limit capacity, or Search throughput. The report combines one
checksum-verified admitted dataset measurement with synthetic cache-stress
evidence; it does not establish profitability, economic qualification, Search
capacity, or Paper/Testnet/live authority. Fresh production Search remains
fail-closed.

## Post-implementation verification

The prepared identity is now checked before the raw cache or archive loader. A
hit returns the same immutable `PreparedMarketData` object without raw lookup,
normalization, or indicator calculation. Raw and prepared market-entry
estimates now apply the measured fourfold factor; the existing 32-entry and
64 MiB limits still evict entries through the same LRU policy.

The focused regression uses 48,000 deterministic bars under the default
64 MiB/32-entry cache. The calibrated entry estimates are 12,288,816 bytes for
raw and 55,296,816 bytes for prepared; together they exceed the cache bound, so
the first insertion evicts raw while retaining prepared. A second same-key
request records one prepared hit, one total archive load/normalization pass,
one indicator calculation, and no additional eviction. The test verifies both
requests return the same prepared object, exact key, candle tuple, and
indicator snapshots; cached estimated memory remains within the configured
limit.

Focused verification passed: `pytest
gridlab-studio/tests/test_ticket156_prepared_cache_reuse.py -q` (2 tests);
the existing cache-bound, prepared-parity, and memory-diagnostic regressions
passed via three selected tests from
`gridlab-studio/tests/test_ticket75_research_reuse.py`; Ruff and
`git diff --check` passed. The Python test process printed the Windows WMI
`0x8007000e` diagnostic during pandas import and existing Pydantic/Starlette
warnings, then exited successfully. These fixtures verify cache behavior and
identity only; no economic or capacity qualification is claimed.
