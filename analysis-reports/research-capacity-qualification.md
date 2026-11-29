# Ticket 92 — Research capacity qualification boundary

- Qualification schema: `research-capacity-qualification/v1`
- Boundary schema: `research-capacity-boundaries/v1`
- Workload declaration: `research-capacity-workloads/v1`
- Report identity: `sha256:875229dfd3ab4e75ab63c3fe8cc4fcb2a8bce41230c4b1767152ff8915af3b7a`
- Workstation identity: `sha256:6e58472ffe0d3d365dcd3c38f6ad45e6f1005b062e8701f3b22c5e28e07290df`
- Capacity-scope identity: `sha256:6368258a06881ef7158a175f9e5c224095d20a6425f1ccaf8744104556c3ae2a`
- Decision: **BOUNDED**

This is a bounded local research-capacity decision. Capacity evidence is not profitability evidence, does not validate a strategy, and grants no Paper, Testnet, live, or real-funds authority.

## Enforced workload boundary

The backend rejects a plan before durable job creation when it falls outside these classes. Compact outcome generation is kept separate from canonical economic replay.

| Workload class | Boundary | Fidelity/stage | Decision |
| --- | --- | --- | --- |
| `selected-canonical-replay` | 1 trial; ≤525,600 bars | `canonical_strict_replay` / `selected_configuration` | **BOUNDED** |
| `bounded-canonical-search` | ≤512 total canonical replays; ≤129,600 bars; ≤8 finalists | `canonical_strict_replay` / `discovery_plus_bounded_finalists` | **BOUNDED** |
| `compact-staged-family` | ≤10,000 compact rows; ≤512 total canonical replays | `compact_outcomes_are_not_economic_replay` / `compact_outcomes_with_bounded_canonical_subset` | **BOUNDED** |
| `full-canonical-10000-trial-replay` | 10,000 canonical trials | `canonical_strict_replay` / `all_trials_canonical_replay` | **UNQUALIFIED** |

The full 10,000-trial canonical workload remains explicitly **UNQUALIFIED** and cannot be presented as production-ready. The shared heavy-job lease keeps concurrency at one.

## Measurements

Ticket 79's expensive measurements are retained as raw evidence with their original source/report identity; they were not silently generalized. The new bounded probe exercises the production search service, durable SQLite lifecycle, status projection, artifact sealing, cache reuse, restart/reattachment path, and one finalist.

| Evidence | Measurement | Interpretation |
| --- | ---: | --- |
| Warm 93,000-bar canonical replay | 2.001619s; RSS 525963264 B | predecessor measurement, source-bound |
| Warm 525,600-bar canonical replay | 10.521201s; RSS 1989275648 B | predecessor measurement, source-bound |
| 512-trial / 90-day family | 842.283514s; CPU 768.224%; memory 613236736 B | predecessor measurement, source-bound |
| Bounded production path | 4.202106s; 32 trials; 32 artifact bindings | current scoped implementation |
| Restart/cache reuse | executed 0; reused 32; cache reuse `True` | proven |
| Artifact sealing / disk growth | 0.453536s; 22106112 B | raw staged evidence |
| Heartbeat | max 823.145 ms vs 50.0 ms target | bounded lifecycle policy; target missed |
| Lifecycle metadata | full snapshot 11,155,116 B; Ticket 81 operator projection 96,462 B | polling uses compact projection; full snapshot target not supported |
| Cancellation / retry | 125.592 ms; worker retry `True` | proven in predecessor controls |

## Identity and reuse rules

- Current report source revision at measurement: `984cfac0ffcd60dbe24c9131ace4437be9c0ffac`; current capacity-scope identity: `sha256:6368258a06881ef7158a175f9e5c224095d20a6425f1ccaf8744104556c3ae2a`.
- Dependency identity: `sha256:f738503f9c0f22ffcf79628360e1cacf224a577ab2e52edda24eac02b92c4f45`; workload identity: `sha256:8d5108f70a6e0a5f8156224257d2e9597c845b29465194795f8a0b2f98a605c3`; data/input identity: `sha256:9af71ac8f337e3f5241f169f6eada0fa18fae11451b4ef0d792b10ec6a070f07`; search identity: `sha256:3208a19e1bdda12418acca33baba430dad922ecbaf5f333f6ddcd84026d335d7`.
- Reused predecessor report `sha256:2a6c973f0e87737d87a3b78c2fba3f58ceb5236955472901414662bdbbdf135b` only as source-bound historical measurements. A changed economic, engine, build, dependency, data, or search identity invalidates artifact reuse; the existing exact cache identity remains authoritative.
- The repository was dirty because unrelated user-owned build/test files were present. The capacity source scope is content-identified, and any change within that scope invalidates this report.

## Operational measurement scope

The infrastructure capacity-report contract also names isolation, cost, log, and incident measurements. This is a local research workstation with no venue connection or cloud billing path, so those dimensions are recorded explicitly below rather than inferred from benchmark output:

| Dimension | Outcome | Boundary |
| --- | --- | --- |
| Resource | **MEASURED** | CPU, memory, disk growth, artifact size, and wall time are source-bound predecessor/current-path evidence. |
| Latency | **MEASURED** | Heartbeat, cancellation, sealing, and bounded lifecycle timings are recorded; heartbeat target remains missed. |
| Recovery | **MEASURED** | Restart/reattachment, cache reuse, cancellation, and worker retry are recorded. |
| Isolation | **BOUNDED** | Project-scoped durable SQLite identity and one heavy-job lease are measured; no multi-tenant or venue isolation claim. |
| Cost | **NOT_MEASURED** | No cloud/venue spend is incurred by this local qualification path. |
| Log | **NOT_MEASURED** | No production log-volume/retention telemetry is part of this local run. |
| Incident | **NOT_MEASURED** | No production incident history is being generalized from this research workstation. |


## Decision and remaining limits

**BOUNDED.** Selected canonical replay and bounded search are admitted only within the declared range/total-canonical-replay/fidelity/concurrency envelopes. Compact staged planning may retain 10,000 outcomes, but it cannot authorize 10,000 canonical economic replays. Heartbeat latency and full lifecycle snapshots remain outside their original targets and are represented as bounded operational policies, not hidden as passes.

This qualification does not prove profitability, robustness, candidate eligibility, promotion readiness, or trading authority.

## Raw warnings

- The declared archive input is a deterministic synthetic qualification fixture, not a Binance production archive.
- The 10,000-trial staged family qualifies compact-outcome generation/persistence plus eight canonical finalist replays; it is not a claim that 10,000 full 90-day replays fit the workstation.
- Absolute wall-clock and resource measurements are workstation-specific and must be requalified after material host, dependency, engine, or workload changes.
- Trial-family reference parity covers ordinal 0 once per family; bar-level reference parity covers every repeated bar workload.
- Unqualified capacity: staged-10000-full-canonical-replay was not measured.
- Missed budget: heartbeat-latency observed 823.1446999998298 milliseconds against 50.0.
- Missed budget: job-metadata observed 11155116.0 bytes against 100000.0.
- Ticket 92 decision is BOUNDED: only the declared workload classes are admitted before execution.
- The full 10,000-trial canonical replay remains UNQUALIFIED and is rejected before durable job creation.
- Heartbeat target was missed; bounded lifecycle status uses compact projections and slow/stale states rather than claiming the 50 ms target.
- Full lifecycle snapshots exceed the original metadata target; operator polling uses the Ticket 81 compact projection and never loads the full trial ledger.
- Isolation is bounded to the project-scoped local durable store; cost, production log-volume, and incident-history dimensions were not measured and are not generalized.
- Capacity evidence is not profitability evidence and grants no Paper, Testnet, live, or real-funds authority.

## Ticket 95 same-boundary requalification

- Prior Ticket 92 report identity: `sha256:875229dfd3ab4e75ab63c3fe8cc4fcb2a8bce41230c4b1767152ff8915af3b7a`
- Requalification state: `MEASURED`
- Current source-scope identity: `sha256:21c2da8b8ee820aac8df4e19e132fbfa319190f2c3bf0ef5a03547b6db1fbd05`
- Workload report: [Ticket 95 profile](ticket-95-bounded-search-profile.md)
- Workload identity: `sha256:3600b08c8ec2eb251913804a9a603293e8fbb8570c243bffcd7321806a9f300b`
- Pre-optimization comparison baseline end-to-end elapsed: `10732.706561` seconds
- After-run end-to-end elapsed: `6996.833616` seconds
- End-to-end wall-time reduction: `34.808%`
- Declared 512-trial wall-time target: `900.0` seconds; outcome `MISSED`
- Optimization outcome: `OPTIMIZATION_RETAINED`
- Final comparison: `OPTIMIZATION_RETAINED`

The run uses deterministic verified synthetic data, not Binance market data. Historical measurements remain source-bound predecessor evidence. This requalification does not change the bounded admission envelope, and the 10,000-trial canonical class remains unqualified.
