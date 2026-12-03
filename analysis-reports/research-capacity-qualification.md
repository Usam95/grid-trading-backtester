# Ticket 92 — Research capacity qualification boundary

- Qualification schema: `research-capacity-qualification/v1`
- Boundary schema: `research-capacity-boundaries/v1`
- Workload declaration: `research-capacity-workloads/v1`
- Report identity: `sha256:9cdf5405854a3c238672556873881b2990618a5d10f4f2db4b09346bcacbd45b`
- Workstation identity: `sha256:9139b69176fd9203bf2e25aa3f2ca1c328694740621dbf105a988fe3c65724aa`
- Capacity-scope identity: `sha256:04055ccb2c7c3e063c77af27c99404ad0f2bac34f6b219d91e68d7346bf8b661`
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

Ticket 79's expensive raw measurements are retained with their source/report identities and reused only after exact workstation, source, capacity-scope, dependency, and workload checks. The new bounded probe separately exercises the production search service, durable SQLite lifecycle, status projection, artifact sealing, cache reuse, restart/reattachment path, and one finalist.

| Evidence | Measurement | Interpretation |
| --- | ---: | --- |
| Warm 93,000-bar canonical replay | 1.616368s; RSS 475607040 B | Ticket 79 raw measurement; exact current-host inputs |
| Warm 525,600-bar canonical replay | 9.465796s; RSS 1927999488 B | Ticket 79 raw measurement; exact current-host inputs |
| 512-trial / 90-day family | 675.013720s; CPU 764.530%; memory 561463296 B | Ticket 79 raw measurement; exact current-host inputs |
| Bounded production path | 5.639313s; 32 trials; 32 artifact bindings | current scoped implementation |
| Restart/cache reuse | executed 0; reused 32; cache reuse `True` | proven |
| Artifact sealing / disk growth | 0.701431s; 25509888 B | raw staged evidence |
| Heartbeat | max 1077.440 ms vs 50.0 ms target | bounded lifecycle policy; target missed |
| Lifecycle metadata | full snapshot 7,744 B; Ticket 81 operator projection 91,505 B | polling uses compact projection; full snapshot target not supported |
| Cancellation / retry | 65.260 ms; worker retry `True` | proven in predecessor controls |

## Identity and reuse rules

Ticket 79 raw report `sha256:24433b5d346f7a2346c1fa73283b1d59b002f09c3334f6b10a47fee859f74c6e` is the source-bound predecessor input to this Ticket 92 qualification. Its workstation `sha256:9139b69176fd9203bf2e25aa3f2ca1c328694740621dbf105a988fe3c65724aa`, source revision `823c1b99b463dcedbc9b82a364a86b9240b4c199`, capacity-scope identity `sha256:04055ccb2c7c3e063c77af27c99404ad0f2bac34f6b219d91e68d7346bf8b661`, and dependency identity `sha256:6de9f27afd4830b1cc03ce9a3072db00b5b17df1e86fccd88c5e6f57fff534b5` match the current qualification inputs. Here, `predecessor` describes pipeline order, not a measurement from a prior workstation. The Ticket 79 benchmark uses a deterministic synthetic fixture; Ticket 59's candidate evidence uses the checksum-verified production archive.

- Raw measurement source revision: `823c1b99b463dcedbc9b82a364a86b9240b4c199`; Ticket 92 qualification source revision: `823c1b99b463dcedbc9b82a364a86b9240b4c199`; capacity-scope identity: `sha256:04055ccb2c7c3e063c77af27c99404ad0f2bac34f6b219d91e68d7346bf8b661`.
- Dependency identity: `sha256:6de9f27afd4830b1cc03ce9a3072db00b5b17df1e86fccd88c5e6f57fff534b5`; workload identity: `sha256:8d5108f70a6e0a5f8156224257d2e9597c845b29465194795f8a0b2f98a605c3`; data/input identity: `sha256:9af71ac8f337e3f5241f169f6eada0fa18fae11451b4ef0d792b10ec6a070f07`; search identity: `sha256:3208a19e1bdda12418acca33baba430dad922ecbaf5f333f6ddcd84026d335d7`.
- Reused exact-input Ticket 79 raw report `sha256:24433b5d346f7a2346c1fa73283b1d59b002f09c3334f6b10a47fee859f74c6e` as the Ticket 92 predecessor input. Here `predecessor` describes pipeline order, not a prior-workstation measurement. A changed economic, engine, build, dependency, data, or search identity invalidates artifact reuse; the existing exact cache identity remains authoritative.
- Capacity source status at measurement: `clean`. Only the declared Search source paths and `uv.lock` determine this status; unrelated documentation, frontend, test, and report edits do not mark capacity inputs dirty.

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
- Missed budget: heartbeat-latency observed 1077.4396999913733 milliseconds against 50.0.
- The 512-trial 90-day family used 1 sample(s); rerun with --trial-repeats 3 for a spread estimate.
- Ticket 92 decision is BOUNDED: only the declared workload classes are admitted before execution.
- The full 10,000-trial canonical replay remains UNQUALIFIED and is rejected before durable job creation.
- Heartbeat target was missed; bounded lifecycle status uses compact projections and slow/stale states rather than claiming the 50 ms target.
- Full lifecycle snapshots exceed the original metadata target; operator polling uses the Ticket 81 compact projection and never loads the full trial ledger.
- Isolation is bounded to the project-scoped local durable store; cost, production log-volume, and incident-history dimensions were not measured and are not generalized.
- Capacity evidence is not profitability evidence and grants no Paper, Testnet, live, or real-funds authority.
