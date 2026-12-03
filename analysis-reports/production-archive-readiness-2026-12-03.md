# Production archive readiness — 2026-12-03

This is a metadata and checksum inventory of the backend-owned Binance Spot
EUR archive, observed after the Ticket 116 PEPEEUR repair. It did not decode
market-value columns or run research. The authoritative, repeatable result is
the backend `GET /api/studio/production-archive/inventory` response; this table
is a dated snapshot of that result. The index was refreshed at
`2026-12-03T19:01:01.897801+00:00`.

| Symbol | Locally admitted coverage (UTC, end exclusive) | Verified duration (days) | Strict replay | Planned repairs |
| --- | --- | ---: | --- | ---: |
| ADAEUR | 2021-01-01 to 2026-07-28 | 1822.0 | blocked | 4 |
| BNBEUR | 2020-01-03 08:00 to 2026-07-28 | 2004.7 | partial | 14 |
| BTCEUR | 2020-01-03 08:00 to 2026-07-29 | 2005.7 | blocked | 13 |
| DOGEEUR | 2021-01-29 12:00 to 2026-07-28 | 1793.5 | partial | 8 |
| ETHEUR | 2020-01-03 08:00 to 2026-07-28 | 2004.7 | blocked | 13 |
| LTCEUR | 2021-01-01 to 2026-07-28 | 1822.0 | partial | 10 |
| PEPEEUR | 2024-05-23 08:00 to 2026-12-03 | 923.7 | partial | 0 |
| SOLEUR | 2021-05-28 10:00 to 2026-07-28 | 1763.6 | blocked | 4 |
| XLMEUR | 2021-01-01 to 2026-07-28 | 1822.0 | partial | 9 |
| XRPEUR | 2020-01-03 08:00 to 2026-07-29 | 2005.7 | blocked | 13 |

All active local partition manifests and Parquet file checksums passed the
inventory verification. The refreshed index still has 41 pending partitions.
The 88 remaining plan items comprise 41 official partition acquisitions and
47 metadata/source-quality reconciliations. A repair item is not proof that
official source bytes are available or that a historical gap can be filled.
The inventory response carries each symbol's exact gaps, blockers, identities,
admitted bytes, and separate pending byte estimates.

The completed PEPEEUR durable repair processed six partitions and advanced its
local coverage through 2026-12-03 UTC. Its strict replay state remains partial;
zero planned repairs therefore does not mean continuous strict replay over the
whole local span. No symbol in this snapshot is archive-wide strict replay
ready. Research should select only backend-verified continuous intervals after
the remaining quality and coverage findings are reviewed.
