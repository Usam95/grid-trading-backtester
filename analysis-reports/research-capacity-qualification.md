# Ticket 92 — Research capacity qualification boundary

- Qualification schema: `research-capacity-qualification/v1`
- Boundary schema: `research-capacity-boundaries/v1`
- Workload declaration: `research-capacity-workloads/v2`
- Report identity: `sha256:3be96fae270eff02a96c1a60d058e8aa229a1be4222ef4b9ef519ff1451f1d52`
- Workstation identity: `sha256:9139b69176fd9203bf2e25aa3f2ca1c328694740621dbf105a988fe3c65724aa`
- Capacity-scope identity: `sha256:d456109765d590e6987a8dbd833e1fa35b0d88ffdba4ef6d3eda9749fed02bba`
- Decision: **BOUNDED**

This is a bounded local research-capacity decision. Capacity evidence is not profitability evidence, does not validate a strategy, and grants no Paper, Testnet, live, or real-funds authority.

## Enforced workload boundary

The backend rejects a plan before durable job creation when it falls outside these classes. Compact outcome generation is kept separate from canonical economic replay.

| Workload class | Boundary | Fidelity/stage | Decision |
| --- | --- | --- | --- |
| `selected-canonical-replay` | 1 trial; ≤525,600 bars | `canonical_strict_replay` / `selected_configuration` | **BOUNDED** |
| `bounded-canonical-search` | ≤32 total canonical replays; ≤129,600 bars; ≤8 finalists | `canonical_strict_replay` / `discovery_plus_bounded_finalists` | **BOUNDED** |
| `compact-staged-family` | ≤10,000 compact rows; ≤32 total canonical replays | `compact_outcomes_are_not_economic_replay` / `compact_outcomes_with_bounded_canonical_subset` | **BOUNDED** |
| `full-canonical-10000-trial-replay` | 10,000 canonical trials | `canonical_strict_replay` / `all_trials_canonical_replay` | **UNQUALIFIED** |

The full 10,000-trial canonical workload remains explicitly **UNQUALIFIED** and cannot be presented as production-ready. The shared heavy-job lease keeps concurrency at one.

## Measurements

Ticket 79's expensive raw measurements are retained with their source/report identities and reused only after exact workstation, source, capacity-scope, dependency, and workload checks. The new bounded probe separately exercises the production search service, durable SQLite lifecycle, status projection, artifact sealing, cache reuse, restart/reattachment path, and one finalist.

| Evidence | Measurement | Interpretation |
| --- | ---: | --- |
| Warm 93,000-bar canonical replay | 1.733608s; RSS 509313024 B | Ticket 79 raw measurement; exact current-host inputs |
| Warm 525,600-bar canonical replay | 9.806897s; RSS 2097422336 B | Ticket 79 raw measurement; exact current-host inputs |
| 32-trial / 90-day family | 27.831749s; CPU 652.654%; memory 582103040 B | Ticket 79 raw measurement; exact current-host inputs |
| Bounded production path | 4.291554s; 32 trials; 32 artifact bindings | current scoped implementation |
| Restart/cache reuse | executed 0; reused 32; cache reuse `True` | proven |
| Artifact sealing / disk growth | 0.227130s; 27365376 B | raw staged evidence |
| Heartbeat | max 981.157 ms vs 50.0 ms target | bounded lifecycle policy; target missed |
| Lifecycle metadata | full snapshot 10,004 B; Ticket 81 operator projection 12,259 B | polling uses compact projection; full snapshot target not supported |
| Cancellation / retry | 47.960 ms; worker retry `True` | proven in predecessor controls |

## Identity and reuse rules

Ticket 79 raw report `sha256:2684cfeb12ddca0a2611ad56897797144b43d5a4787ca5261e4e72308609a9a3` is the source-bound predecessor input to this Ticket 92 qualification. Its workstation `sha256:9139b69176fd9203bf2e25aa3f2ca1c328694740621dbf105a988fe3c65724aa`, source revision `a719473e9bac82b236360a3897db54d862ecfabd`, capacity-scope identity `sha256:d456109765d590e6987a8dbd833e1fa35b0d88ffdba4ef6d3eda9749fed02bba`, and dependency identity `sha256:e549b89cf8bb61dec75e6048293b07de0147e34caf781f320b8e860948ddc142` match the current qualification inputs. Here, `predecessor` describes pipeline order, not a measurement from a prior workstation. The Ticket 79 benchmark uses a deterministic synthetic fixture; Ticket 59's candidate evidence uses the checksum-verified production archive.

- Raw measurement source revision: `a719473e9bac82b236360a3897db54d862ecfabd`; Ticket 92 qualification source revision: `a719473e9bac82b236360a3897db54d862ecfabd`; capacity-scope identity: `sha256:d456109765d590e6987a8dbd833e1fa35b0d88ffdba4ef6d3eda9749fed02bba`.
- Dependency identity: `sha256:e549b89cf8bb61dec75e6048293b07de0147e34caf781f320b8e860948ddc142`; workload identity: `sha256:c03aef16458dcd410057baeeea160970609bbb6c652057cc8780de1effee5fdc`; data/input identity: `sha256:9af71ac8f337e3f5241f169f6eada0fa18fae11451b4ef0d792b10ec6a070f07`; search identity: `sha256:3208a19e1bdda12418acca33baba430dad922ecbaf5f333f6ddcd84026d335d7`.
- Reused exact-input Ticket 79 raw report `sha256:2684cfeb12ddca0a2611ad56897797144b43d5a4787ca5261e4e72308609a9a3` as the Ticket 92 predecessor input. Here `predecessor` describes pipeline order, not a prior-workstation measurement. A changed economic, engine, build, dependency, data, or search identity invalidates artifact reuse; the existing exact cache identity remains authoritative.
- Capacity source status at measurement: `measured-working-tree`. Only the declared Search source paths and `uv.lock` determine this status; unrelated documentation, frontend, test, and report edits do not mark capacity inputs dirty.

## Operational measurement scope

The infrastructure capacity-report contract also names isolation, cost, log, and incident measurements. This is a local research workstation with no venue connection or cloud billing path, so those dimensions are recorded explicitly below rather than inferred from benchmark output:

| Dimension | Outcome | Boundary |
| --- | --- | --- |
| Resource | **MEASURED** | CPU, memory, disk growth, artifact size, and wall time come from the exact-input Ticket 79 raw run plus the bounded current Ticket 92 production path. |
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
- The production staged service was measured on one bounded 32-trial family with durable status, cache reuse, and one finalist artifact. The separate 10,000-row probe measures compact persistence only; it is not a claim that 10,000 full canonical replays fit the workstation.
- Absolute wall-clock and resource measurements are workstation-specific and must be requalified after material host, dependency, engine, or workload changes.
- Trial-family reference parity covers ordinal 0 once per family; bar-level reference parity covers every repeated bar workload.
- Unqualified capacity: staged-10000-full-canonical-replay was not measured.
- Missed budget: heartbeat-latency observed 981.1574999985169 milliseconds against 50.0.
- Ticket 92 decision is BOUNDED: only the declared workload classes are admitted before execution.
- The full 10,000-trial canonical replay remains UNQUALIFIED and is rejected before durable job creation.
- Heartbeat target was missed; bounded lifecycle status uses compact projections and slow/stale states rather than claiming the 50 ms target.
- Full lifecycle snapshots exceed the original metadata target; operator polling uses the Ticket 81 compact projection and never loads the full trial ledger.
- Isolation is bounded to the project-scoped local durable store; cost, production log-volume, and incident-history dimensions were not measured and are not generalized.
- Capacity evidence is not profitability evidence and grants no Paper, Testnet, live, or real-funds authority.
