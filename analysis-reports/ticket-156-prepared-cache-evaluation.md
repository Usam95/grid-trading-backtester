# Ticket 156 — Prepared market cache evaluation

## Decision

The repeated prepared-data workload is material when an LRU limit evicts the
prepared entry between identical requests: the second 80,000-bar preparation
took 18.489 seconds and repeated both archive-load and indicator work. The
current lookup order also reloads raw data before checking for an otherwise
resident prepared entry. Correct the lookup order and calibrate cache byte
estimates from the bounded memory observation below. Keep the existing 32-entry
and 64 MiB production bounds; do not pin job data or raise the cache budget.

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
- One process requested the same 80,000-bar, one-minute synthetic input twice
  through `_prepared_market_data`. Both requests used the same fixed
  `dataset_identity` (`d` repeated 64 times), `range_identity` (`r` repeated 64
  times), configuration, repository root, and prepared key. The source loader
  returned an in-memory deterministic candle fixture; no production archive,
  Search service admission, SQLite job store, or market data was used.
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
cache estimate. The peak while raw and prepared construction overlapped was
`110,278,336` bytes. This supports a conservative fourfold correction to the
entry estimates for the measured fixture. It does not establish exact RSS or a
universal object-size ratio; keep the cache hard-bounded and treat the factor as
a measured safety estimate, not a memory guarantee.

Both requests used prepared key
`sha256:1400e87e72cca83395f8b28aabde96e0700e24f81f92125a3a9f393aa57b815f`.
Their deterministic prepared-output SHA-256 was
`9ec2858637a9dc202613ce4cab91a93daac08a2c755dd0a6e3f832246f49e3e1` for each
request; the outputs were exact matches despite duplicate work.

## Limits and result

A separate 200,000-bar attempt using the default cache limit did not finish
within a 90-second bounded window and was stopped before any production change;
it yielded no result and is excluded from the measurements above. The scaled
24 MiB result isolates the LRU ordering defect but does not claim default-limit
capacity or Search throughput. The report is synthetic cache evidence only; it
does not establish profitability, economic qualification, Search capacity, or
Paper/Testnet/live authority. Fresh production Search remains fail-closed.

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
