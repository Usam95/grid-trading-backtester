# Production archive readiness — 2026-12-03

This is the backend-owned Binance Spot EUR archive inventory after the dataset
preparation run. The index was refreshed at `2026-12-03T20:45:54.176538+00:00`;
its metadata identity is
`4066d44091b4843fea7ccc5fed85143ec2352c890ddbb7f9dc8c810768440b71`.
The current inventory identity is
`b1e936b0827720dd473502c1e36fcc859c869412d602a86bf207bde87fe0d4a6`.
The authoritative, repeatable result is the backend
`GET /api/studio/production-archive/inventory` response. This dated report
does not replace it.

| Symbol | Locally admitted coverage (UTC, end exclusive) | Admitted MiB | Known quality partitions | Full-span strict replay |
| --- | --- | ---: | ---: | --- |
| ADAEUR | 2020-11-13 10:00 to 2026-12-03 | 124.6 | 9 | blocked |
| BNBEUR | 2020-01-03 08:00 to 2026-12-03 | 148.0 | 13 | blocked |
| BTCEUR | 2020-01-03 08:00 to 2026-12-03 | 237.3 | 13 | blocked |
| DOGEEUR | 2021-01-29 12:00 to 2026-12-03 | 119.8 | 7 | blocked |
| ETHEUR | 2020-01-03 08:00 to 2026-12-03 | 205.6 | 13 | blocked |
| LTCEUR | 2020-11-06 10:00 to 2026-12-03 | 118.2 | 9 | blocked |
| PEPEEUR | 2024-05-23 08:00 to 2026-12-03 | 34.9 | 0 | ready |
| SOLEUR | 2021-05-28 10:00 to 2026-12-03 | 127.4 | 4 | blocked |
| XLMEUR | 2020-12-11 10:00 to 2026-12-03 | 79.5 | 8 | blocked |
| XRPEUR | 2020-01-03 08:00 to 2026-12-03 | 143.7 | 13 | blocked |

All active local partition manifests and Parquet checksums passed verification.
Actual admitted bytes total 1,404,026,840. The archive has **zero pending
partitions**. The 89 remaining plan rows are `review_known_source_quality_gap`
items for older checksum-valid official partitions. They are source-quality
findings, not outstanding downloads or automatic metadata repairs.

The nine symbols other than PEPEEUR each have a continuous backend-verified
strict replay range `[2023-04-01T00:00:00Z, 2026-12-03T00:00:00Z)` (1,342
days). PEPEEUR has one continuous range
`[2024-05-23T08:00:00Z, 2026-12-03T00:00:00Z)`. Therefore the common ten-symbol
strict replay range is
`[2024-05-23T08:00:00Z, 2026-12-03T00:00:00Z)`; for the other nine,
the common range starts on 2023-04-01. The blocked full-span label on nine
symbols does not block these clean intervals. A one-day strict replay snapshot
for `[2026-12-01, 2026-12-02)` succeeded for every symbol with exactly 1,440
candles each. This validates the production snapshot path on a recent day;
the continuous interval boundaries come from backend-verified range metadata.

The 89 older quality-affected months retain genuine gaps or excluded invalid
one-minute source rows. Their monthly source files match published checksums.
One full-month replacement probe using independently checksummed official
daily BTCEUR March 2023 files produced the same 81 gaps and one invalid row,
so the existing monthly partition remained active. Separately, the eight
distinct malformed timestamps were checked against checksum-valid official
daily files: seven have a row with an incomplete one-minute close time and
one has no row at that timestamp. Daily archives therefore do not establish
a valid repair for these findings. The source defects remain visible and
excluded from strict replay intervals; no candles were invented or altered.

The data preparation used durable, bounded archive jobs and preserved admitted
historical partitions. It did not run research, choose a candidate, or change
historical research records. The future research calendar and decision policy
still need to be chosen against the verified intervals above.
