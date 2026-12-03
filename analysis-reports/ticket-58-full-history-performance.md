# Ticket 58 full-history performance qualification

## Predeclared workload and budgets

The qualification uses one deterministic, generated 525,600-bar, one-minute
BTCEUR history and the canonical engine. It is synthetic capacity evidence, not
production-data, profitability, or trading-authority evidence. The full engine
run is executed once and its immutable result is reused for route and browser
measurements.

| Measure | Budget | Method |
| --- | ---: | --- |
| Canonical engine plus evidence projection | ≤ 30 s | Time engine and typed grid/trade projection separately |
| Initial `grid_and_trades` JSON | ≤ 1 MiB | Serialize the returned section after exact bars are externalized |
| Exact history per artifact | ≤ 64 MiB compressed | Sum immutable chunk payload sizes |
| Uncompressed chunk size | ≤ 1 MiB | Verify each persisted chunk |
| Compressed chunk size | ≤ 1 MiB | Verify each persisted chunk |
| Exact-source manifest | ≤ 256 KiB | Canonical JSON of the exact-source manifest |
| Exact range response | ≤ 1 MiB | Serialize a maximum 4,096-bar route response |
| Exact range route | ≤ 1 s | One maximum-size range request crossing chunk boundaries |
| Browser chart visible | ≤ 5 s | Wall time from browser test start through chart visibility |
| Browser wheel zoom | ≤ 750 ms | Wall time until the displayed source range changes |
| Browser exact expansion | ≤ 2 s | Wall time from requesting an aggregate to showing exact bars |

The initial-section and exact-range response caps are enforced by the backend.
If a measured operational budget is missed, the result remains explicitly
incomplete and the acceptance criterion stays open; limits will not be raised
after observing a measurement.

## Results (2026-12-03)

The generated canonical-engine run used 525,600 one-minute bars and produced
2,040 initial points with 16 event-anchor bars. Engine execution took 9.221 s;
evidence projection took 5.054 s (14.275 s combined). Artifact-first
publication took 11.954 s.

| Measure | Observed | Budget | Result |
| --- | ---: | ---: | --- |
| Initial section JSON | 935,631 bytes | 1,048,576 bytes | Pass |
| Exact history storage | 9,488,838 compressed bytes in 514 chunks | 67,108,864 bytes | Pass |
| Largest uncompressed chunk | 238,020 bytes | 1,048,576 bytes | Pass |
| Exact-source manifest | 159,045 bytes | 262,144 bytes | Pass |
| Cross-chunk range loaded | 31,091 compressed bytes; 846,688 decoded bytes across five chunks | Bounded to intersecting chunks | Pass |
| 4,096-bar range response | 679,075 bytes | 1,048,576 bytes | Pass |
| 4,096-bar range route, fresh backend process | 0.075 s | 1 s | Pass |
| First section read after artifact-first publication | 0.049 s | Browser visibility ≤ 5 s | Pass |
| Browser chart visible | 730 ms | 5 s | Pass |
| Browser wheel zoom | 386 ms | 750 ms | Pass |
| Browser exact expansion | 543 ms | 2 s | Pass |

Two earlier seeds used the legacy embedded-result path. Their first section
reads took about 41–48 s because they migrated the complete source job to
immutable artifacts on demand. Current production research jobs are created
with `result_storage="artifacts"`; the final seed used that same publication
contract. The first artifact-first section read took 0.049 s. The first range
call inside the memory-heavy generator process took 1.654 s, while the same
request in a fresh backend process took 0.075 s. The real-backend browser
timings above use the artifact-first result. Legacy migration latency remains a
separate limitation; it is not evidence that the current artifact-first path
misses its budget.

The browser and storage evidence is generated synthetic capacity evidence from
the canonical engine. It does not establish production archive quality or
candidate profitability.
