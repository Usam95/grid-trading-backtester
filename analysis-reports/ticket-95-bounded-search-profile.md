# Ticket 95 — Profile and reduce bounded-search waste

- Status: **OPTIMIZATION_RETAINED**
- Feature branch: `codex/ticket-95-bounded-search-profile`
- Ticket 94 integration base: `codex/regime-aware-research-studio-migration`
- Workload: `sha256:3600b08c8ec2eb251913804a9a603293e8fbb8570c243bffcd7321806a9f300b`
- Source data: deterministic verified synthetic SOLEUR 1-minute archive, 90 days; not Binance data.
- Boundary: 512 canonical trials, 129,600 bars, eight workers, one heavy job; no refinement or finalist replays. The 10,000-trial canonical class remains **UNQUALIFIED**.

Capacity evidence is not profitability evidence and does not grant Paper, Testnet, live, or real-funds authority.

## Controlled measurements

| Measure | Baseline | After |
| --- | ---: | ---: |
| End-to-end wall time | 10732.706561 s | 6996.833616 s |
| End-to-end wall-time reduction | — | 34.808% faster |
| 900-second target ratio | 11.925x | 7.774x |
| Canonical trials completed / failed | 512 / 0 of 512 | 512 / 0 of 512 |
| Aggregate peak process-tree RSS | 7379746816 B | 6665043968 B |
| Aggregate process CPU | 204.001% of one CPU | 266.990% of one CPU |
| Runtime store and artifacts | 2564530176 B | 2564599808 B |
| Durable terminal status | COMPLETED | COMPLETED |
| Inclusive process-pool wall interval | 10728.534343899999 s | 6992.5750590000025 s |

Per-trial phase durations below are accumulated worker-seconds. Dividing by the configured worker count is a normalized reference, not a phase wall measurement or a conservative bound. The total process-pool interval includes pool lifecycle, dispatch/wait, worker execution, and result collection; the separate exclusive pool categories use coordinator perf-counter intervals and do not overlap one another.

## Phase attribution

| Phase | Baseline worker-seconds | Worker-seconds / configured workers (reference only) | Normalized reference / end-to-end wall |
| --- | ---: | ---: | ---: |
| artifact_construction_sealing | 1805.297 | 225.662 s | 0.000% |
| canonical_replay | 56598.157 | 7074.770 s | 65.918% |
| durable_persistence | 213.319 | 26.665 s | 0.000% |
| evidence_and_gates | 2593.073 | 324.134 s | 0.000% |
| preparation | 1730.278 | 216.285 s | 0.000% |

## Exclusive wall-clock decomposition (coordinator perf-counter)

| Part | Wall seconds | Share of end-to-end |
| --- | ---: | ---: |
| outside_process_pool | 68.109 | 0.635% |
| process_pool_window | 10664.597 | 99.365% |
| pool: artifact_construction | 0.157 | 0.001% |
| pool: artifact_sealing | 287.339 | 2.677% |
| pool: cancellation_status_polling | 4997.568 | 46.564% |
| pool: canonical_replay | 606.145 | 5.648% |
| pool: durable_result_persistence | 387.489 | 3.610% |
| pool: evidence_and_gates | 0.450 | 0.004% |
| pool: pool_startup_dispatch_idle | 5.931 | 0.055% |
| pool: progress_heartbeat | 4372.037 | 40.736% |
| pool: worker_data_preparation | 7.481 | 0.070% |
| sum of parts | 10732.707 | 100.000% |

These exclusive categories are a priority attribution of overlapping worker and coordinator intervals. When replay overlaps coordinator activity, the priority rule assigns that instant to the coordinator category. The partition is exhaustive and non-overlapping, but its category values are attribution only; they do not identify causal or independently removable end-to-end wall cost.

## Decision

- Declared 512-trial target: 900.0 s; result `MISSED` (11.925x).

- Selected component: `durable cancellation-status polling (250 ms interval)`.
- Selection evidence: `4997.568266099972` s of coordinator wall time (`46.56391412264915%` of baseline end-to-end) was attributed to `coordinator_control`.
- That category measured `4997.568266099972` s before and `1837.389346700571` s after.

Single measured component `durable cancellation-status polling (250 ms interval)` was retained: build-independent inputs, per-trial execution identities, all normalized artifact evidence sections, and durable outcomes match; end-to-end time improved by at least 10%; memory and durable-byte guardrails passed. Raw family, result, and artifact hashes remain recorded and differ where they bind source/build provenance or generated fixture snapshot metadata.

## Identity and evidence comparison

- Baseline source revision / tree identity: `29b09c0b0aa42186e7f691023019ff9524419363` / `sha256:cdd59deec871af0de761731f63a76c1d6041091c8d2bf7c8272956afb9d80836`
- After source revision / tree identity: `29b09c0b0aa42186e7f691023019ff9524419363` / `sha256:b2953c87e91e1a299a9d19dde601563c8ee7c894835af8c34d5c485c1a2392c3`
- Baseline source-scope identity: `sha256:21c2da8b8ee820aac8df4e19e132fbfa319190f2c3bf0ef5a03547b6db1fbd05`
- Baseline dependency / build identity: `sha256:f738503f9c0f22ffcf79628360e1cacf224a577ab2e52edda24eac02b92c4f45` / `sha256:5be59d6dddbebd06be405b6644eb252cf3ecea3891a4174469fad90758fdcb80`
- Baseline workstation identity: `sha256:6e58472ffe0d3d365dcd3c38f6ad45e6f1005b062e8701f3b22c5e28e07290df`
- Dataset / range identity: `0a2f3dd7b4b877944096a88a2bc79d230a937124481a6126128a346b33f28706` / `736cae79784ba02b4389c9591b509857688729aed3592ad213b899fd4caf35dd`
- Input workload identity: `sha256:3600b08c8ec2eb251913804a9a603293e8fbb8570c243bffcd7321806a9f300b`
- Raw family identity (baseline / after): `sha256:c318a410f7ad97322c1dc58796bba7a709e4e2c437c7814ebdb9a8e2a8cda732` / `sha256:a892c6a358d5d2bb6475e5434851bf786f654e2b553be762bb284959a2a24980`
- Baseline trial identity / outcome / artifact-manifest vector digests: `aeea090dfffd3c3314b75de1e0883cc086aedba5c70e13af1f6073a93ef4693a` / `ea03ddba1f08b0e4b8d3bd09fa39b0ac24056eff787aa16fe3f7457cab04a101` / `061c553591e70ad187c694d390a01bd60b27dccc315f43040e9d0f22bbc7a44e`
- Baseline economic metric / artifact-manifest vector digests: `ae3d4745d6d5b9d064b79794ea786b1f579532f286361894dab9a8aa43b27b3a` / `061c553591e70ad187c694d390a01bd60b27dccc315f43040e9d0f22bbc7a44e`
- Before/after equivalence: `pass`
- Same build-independent workload and search definition: `True`
- Same workstation and dependency identities: `True` / `True`
- Same per-trial input and execution identities: `True`
- Same normalized evidence across all seven artifact sections: `True`
- Same gates, ranking, terminal state, and durable counters: `True`
- Raw family identity equal: `False`; raw result/artifact digests equal: `False`.
- Sections with changed raw digests: `evidence_and_audit, overview`. Raw source/build, result, and artifact hashes remain recorded as provenance.
- Normalized evidence comparison removes source/build provenance and only the generated synthetic snapshot manifest hash and retrieval timestamp. It retains dataset/content, range, configuration, execution, economic metrics, ledger evidence, gates, and ranking.
- Baseline phase totals, per-stage cache/pool facts, durable counters, result/artifact fingerprints, gate state, and workload identities are recorded in the adjacent JSON report.

## Warnings and limits

- Both measured runs captured detailed wall intervals. In the committed implementation this capture is opt-in through `GRIDLAB_TICKET95_RECORD_WALL_INTERVALS=1`; ordinary searches default to no interval collection. The reported measurements include the same profiling overhead in both runs.
- End-to-end elapsed and time outside the pool were recovered from durable job lifecycle timestamps because the harness perf-counter start and finish values were not persisted. The exclusive process-pool partition itself uses persisted coordinator perf-counter intervals.
- Dataset is deterministic synthetic fixture data; no market-performance conclusion follows.
- Phase worker-time totals overlap across workers; normalized values are attribution references only and cannot be subtracted from end-to-end wall time to infer a missing component.
- Full 10,000 canonical trial replay remains unqualified.
