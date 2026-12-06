# Ticket 155 — Regime rolling-extrema measurement

## Decision

Proceed with a monotonic-deque implementation for the active prepared Search path and the direct strategy-preparation fallback. The current slice/min/max work is a material part of preparation at a supported 500-bar lookback: on 65,536 synthetic bars, `min` and `max` accounted for 17.46% of profiled `_prepared_market_data` time. The deque prototype produced exactly the same extrema and ran 24.64× faster for that isolated 500-lookback case. At the configured default lookback of 100, the profiled extrema share was 5.18%; at the larger 500 lookback it was material enough to justify the bounded algorithm change.

This is a deterministic synthetic preparation diagnostic, not Search capacity, market, profitability, or trading-authority evidence. The report was recorded before production code was changed. Economic and identity parity remain implementation acceptance checks below.

## Scope and method

- Audited source revision: `44520d5883384bfb4bc5b360dc9003274dff48f3` (`main` after Ticket 154 integration).
- Source file: `gridlab-studio/backend/gridlab_runs.py`, SHA-256 `9b07670475d61aaf7f4675c1e1e0ad7885e0db980da490545c9ab0419bdfb743`.
- Dependency lock SHA-256: `3a24526ae121bdfeee27e6fe3b5d50fb543f13698b3d4736eaaf3175d691e9be`.
- Environment: Python `3.12.10`, Windows 11 `10.0.26300`, AMD64 Family 25 Model 116 Stepping 1, AuthenticAMD.
- Synthetic one-minute close series: `100.0 + ((index * 37) % 211) / 100.0`, producing deterministic repeated ties. Full preparation used matching synthetic OHLCV bars, default regime indicators, and an in-memory `_load_snapshot` substitute. No production archive, Search job, or persisted job store was used.
- The old baseline appended each close, sliced `closes[-lookback:]`, and called built-in `min` and `max`. The prototype used monotonic index deques, expiring indexes outside the expanding warmup/full lookback window. Equal values are retained in arrival order (`>` for minima and `<` for maxima).
- Isolated loop timings use `perf_counter`, five sequential repeats for each input/lookback, median and max-minus-min spread. Full preparation uses three sequential repeats per row. A separate `cProfile` run measured the cumulative built-in `min`/`max` share of `_prepared_market_data`; profiler overhead makes its absolute total time larger than the unprofiled preparation timing.

## Exact output check

All 42 edge-fixture/lookback comparisons matched exactly (`old_lows == deque_lows` and `old_highs == deque_highs`). Fixtures covered empty and singleton inputs, repeated ties and plateaus, increasing and decreasing sequences, and the deterministic periodic series. Lookbacks were `0` (normalized by the production rule to 1), `1`, `2`, `5`, `25`, `100`, and `1000`, including windows longer than the input and expanding warmup.

## Isolated timing comparison

All times are milliseconds; spread is max minus min across five repeats.

| Bars | Lookback | Slice/min/max median | Spread | Deque median | Spread | Speedup |
|---:|---:|---:|---:|---:|---:|---:|
| 1,024 | 25 | 1.12 | 0.59 | 0.68 | 0.02 | 1.66× |
| 1,024 | 100 | 4.69 | 1.71 | 1.07 | 0.08 | 4.38× |
| 1,024 | 500 | 12.81 | 2.53 | 0.73 | 0.03 | 17.53× |
| 4,096 | 25 | 5.05 | 0.87 | 3.37 | 1.37 | 1.50× |
| 4,096 | 100 | 15.55 | 14.58 | 3.59 | 2.23 | 4.33× |
| 4,096 | 500 | 69.13 | 14.72 | 3.10 | 0.44 | 22.31× |
| 16,384 | 25 | 17.18 | 7.02 | 16.08 | 4.05 | 1.07× |
| 16,384 | 100 | 54.91 | 11.78 | 11.32 | 1.31 | 4.85× |
| 16,384 | 500 | 270.55 | 63.67 | 17.52 | 4.34 | 15.44× |
| 65,536 | 25 | 78.62 | 10.95 | 47.39 | 10.78 | 1.66× |
| 65,536 | 100 | 240.17 | 15.13 | 48.31 | 11.07 | 4.97× |
| 65,536 | 500 | 1,074.99 | 75.95 | 43.63 | 4.97 | 24.64× |

## Full preparation and cost share

The profiled share is built-in `min` plus `max` time divided by the cumulative `_prepared_market_data` call time. These are synthetic inputs and preparation timings, not canonical replay throughput.

| Bars | Lookback | Preparation median | Spread | Profiled preparation | Profiled `min` + `max` | Extrema share |
|---:|---:|---:|---:|---:|---:|---:|
| 1,024 | 100 | 0.030 s | 0.099 s | 0.064 s | 0.004 s | 5.94% |
| 8,192 | 100 | 0.345 s | 0.160 s | 0.652 s | 0.039 s | 6.03% |
| 32,768 | 100 | 1.305 s | 0.028 s | 2.538 s | 0.144 s | 5.67% |
| 65,536 | 100 | 2.598 s | 0.376 s | 5.352 s | 0.277 s | 5.18% |
| 65,536 | 500 | 3.703 s | 0.468 s | 6.040 s | 1.054 s | 17.46% |

The 1,024-bar full-preparation spread is larger than its median, and some smaller isolated cases also have broad spread; those values are retained rather than hidden. The larger lookback decision rests on the 65,536-bar profile and the stable 65,536-bar isolated comparison.

## Post-implementation verification

The production helper was timed against the same slice oracle on the same deterministic 65,536-value series, with five sequential repeats:

| Bars | Lookback | Slice oracle median | Spread | Production deque median | Spread | Speedup |
|---:|---:|---:|---:|---:|---:|---:|
| 65,536 | 100 | 0.295 s | 0.024 s | 0.073 s | 0.012 s | 4.02× |
| 65,536 | 500 | 1.253 s | 0.037 s | 0.080 s | 0.012 s | 15.61× |

The production helper's yielded pairs matched the slice oracle exactly in both timing cases. After the change, complete synthetic `_prepared_market_data` preparation measured 3.023 s (0.125 s spread) at lookback 100 and 3.091 s (0.337 s spread) at lookback 500, three repeats each. The pre-change full-preparation batches were not interleaved with these post-change batches, so they are not treated as a paired total-preparation speedup claim.

Focused verification passed: `pytest gridlab/tests/test_rolling_extrema.py gridlab/tests/test_regimegrid_range_lookback.py -q` passed (5 tests); `pytest gridlab-studio/tests/test_ticket155_regime_extrema.py -q` passed (1 test); `ruff check gridlab/src/gridlab/indicators/rolling.py gridlab/src/gridlab/strategy/policies/regime_aware.py gridlab-studio/backend/gridlab_runs.py gridlab/tests/test_rolling_extrema.py gridlab-studio/tests/test_ticket155_regime_extrema.py` passed; and `git diff --check` passed. The prepared-path parity fixture verifies all 256 exact `roll_low`/`roll_high` values against the old slice oracle, then confirms the economic fingerprint, grid epochs, exact order-decision trace, and prepared key match. The Python process printed a Windows WMI/platform `0x8007000e` diagnostic during import but exited successfully; existing Pydantic `schema` field-shadow and FastAPI deprecation warnings were also emitted.

## Implementation acceptance

- The active prepared Search path and non-precomputed strategy fallback now share the monotonic-deque helper; each rolling window remains causal and expands only during warmup.
- Focused tests cover ties, warmup, lookback one, lookback longer than input, and exact old/new extrema equality.
- The prepared synthetic run retains the old exact extrema, economic fingerprint, prepared key, grid epochs, and order-decision trace.
- No current Search capacity or profitability is inferred from this fixture.
