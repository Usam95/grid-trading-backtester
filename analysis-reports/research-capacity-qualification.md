# Ticket 79 — Multi-year research capacity qualification

- Qualification schema: `research-capacity-qualification/v1`
- Workload declaration: `research-capacity-workloads/v1`
- Report identity: `sha256:2a6c973f0e87737d87a3b78c2fba3f58ceb5236955472901414662bdbbdf135b`
- Workstation identity: `sha256:6e58472ffe0d3d365dcd3c38f6ad45e6f1005b062e8701f3b22c5e28e07290df`
- Overall status: **PARTIALLY_QUALIFIED**
- Qualification run: **COMPLETED** (exit code `0`)
- Source revision at run start: `afa29f7efb49fc9022b7dc3a0d68376d2d2723b5`
- Source status at run start: **dirty** (sanitized; arbitrary paths are not embedded)

The measurements below qualify bounded local research capacity only. They do not claim future profitability, cloud-scale capacity, venue readiness, or real-funds authority.

## Capacity limits

| Workload | Status | Observed | Budget | Samples |
| --- | --- | ---: | ---: | ---: |
| `linear-bar-scaling` | **PROVEN** | 4.0 operation_ratio | 4.8 operation_ratio | 1 |
| `replay-93000-bars` | **PROVEN** | 2.001619299990125 seconds | 10.0 seconds | 3 |
| `replay-525600-bars` | **PROVEN** | 10.52120129999821 seconds | 30.0 seconds | 3 |
| `trial-1-family` | **PROVEN** | 10.516997500002617 seconds | — | 3 |
| `trial-32-family` | **PROVEN** | 13.104882999992697 seconds | — | 3 |
| `trial-512-90-day` | **PROVEN** | 842.2835138999799 seconds | 900.0 seconds | 3 |
| `staged-10000-family` | **PROVEN** | 2.5562614999944344 seconds | 60.0 seconds | 1 |
| `staged-10000-full-canonical-replay` | **UNQUALIFIED** | None not_measured | — | 0 |
| `heartbeat-latency` | **MISSED** | 823.1446999998298 milliseconds | 50.0 milliseconds | 50 |
| `heartbeat-scaling` | **PROVEN** | 1.0213318012404127 ratio | 2.0 ratio | 25 |
| `job-metadata` | **MISSED** | 11155116.0 bytes | 100000.0 bytes | 1 |
| `result-section-navigation` | **PROVEN** | 1003.0 bytes_loaded | — | 1 |

## Measured phases

The replay records archive-load fixture materialization, canonical normalization, shared preprocessing, cold and warm engine execution, evidence projection, and result projection separately. Artifact sealing and SQLite persistence are measured in the staged-family section.

| Bars | Warm median | Cold median | Python peak | RSS peak | Fingerprint stable |
| ---: | ---: | ---: | ---: | ---: | --- |
| 1,000 | 0.021s | 0.031s | 205436 B | 219750400 B | True |
| 4,000 | 0.086s | 0.077s | 782668 B | 225775616 B | True |
| 93,000 | 2.002s | 1.853s | 18317996 B | 525963264 B | True |
| 525,600 | 10.521s | 10.995s | 104789404 B | 1989275648 B | True |

## Staged 10,000-trial family

The family retained `10,000` compact outcomes, including `8` finalist artifacts with all declared sections. It completed in `2.556s` against a published `60.0s` workstation budget. Restart checkpoint: `True`. Full 10,000-trial canonical replay capacity remains **UNQUALIFIED**.

## Controls and honest limits

Cancellation latency was `125.592 ms`; a killed worker was retried successfully: `True`. Job metadata was `11,155,116` bytes against the `100,000`-byte limit for `staged_10000_job_snapshot`. Result navigation loaded only the requested section: `1,003` bytes, with no complete-result reload or rerun.

## Warnings

- The declared archive input is a deterministic synthetic qualification fixture, not a Binance production archive.
- The 10,000-trial staged family qualifies compact-outcome generation/persistence plus eight canonical finalist replays; it is not a claim that 10,000 full 90-day replays fit the workstation.
- Absolute wall-clock and resource measurements are workstation-specific and must be requalified after material host, dependency, engine, or workload changes.
- Trial-family reference parity covers ordinal 0 once per family; bar-level reference parity covers every repeated bar workload.
- Unqualified capacity: staged-10000-full-canonical-replay was not measured.
- Missed budget: heartbeat-latency observed 823.1446999998298 milliseconds against 50.0.
- Missed budget: job-metadata observed 11155116.0 bytes against 100000.0.
