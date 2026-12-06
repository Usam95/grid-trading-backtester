# Ticket 162 — Artifact encoding evaluation

**Measured:** 2026-12-06 17:04 UTC  
**Baseline revision:** `4501289ce1544a30298552a2255965cf1e8d3449`  
**Environment:** Windows 11, AMD64 Family 25 Model 116, Python 3.12.10

## Decision

Adopt versioned shared-market artifact v3 with deterministic gzip level 1 for
new shared artifacts. On this bounded workload, compression time fell 59.35%
and the median job-save time fell 23.09%. SHA-256 and decode costs were small
and essentially unchanged. The tradeoff is larger retained data: payload bytes
rose 22.76% and the SQLite file grew 12.53% against shared-market v2. The v3
SQLite file remained 12.93% smaller than Ticket 160's inline baseline.

The read/verification measurements show no uniform improvement, so this change
is justified by write cost only. Fresh Search remains fail-closed; this result
does not qualify capacity, economics, profitability, strict replay, or any
trading authority.

## Workload and method

The input was the checksum-verified BTCEUR dataset
`093cb74b8567f0530d782c5de791778ec8f2783fb8e2567402355e15eb98721d`, with
1,440 one-minute bars and canonical range identity
`0dae451062e9076774d740defda83953e602f8713df23198f03431b9eba51eb7`. Its
manifest SHA-256 was
`dfc17b537f11a7c2d62e92673928d136c9f64c9773fc31a14395ad4cd40c4e7c`; the
canonical OHLCV SHA-256 was
`a45837f787e330c1c2d1942c752ac57e3eb8b36b08c743c195288bf970f548cc`.

Both encodings used the same 16 genuine engine replays with grid levels 4–19.
Those trials share the same verified market bars and preserve distinct
per-trial equity and event anchors. The evaluator timed three encoding passes
per format over 176 payloads per pass, measuring compression, compressed-byte
SHA-256, logical-content SHA-256, and decode separately. It then used three
independent temporary `SqliteStudioRunStore` databases per format to measure
job-save time, retained payload bytes, database file size, and read/verification
methods. Each store run re-expanded all 16 trials and checked normalized
sections and performance price curves. No Search job or capacity admission was
created.

| Measure | Shared-market v2, gzip 9 | Shared-market v3, gzip 1 | Change |
| --- | ---: | ---: | ---: |
| Compression median, 176 payloads | 1.144042 s | 0.465097 s | 59.35% lower |
| Compressed-payload SHA-256 median | 0.001561 s | 0.001851 s | +0.000290 s |
| Logical-content SHA-256 median | 0.010220 s | 0.010237 s | +0.000017 s |
| Decode median | 0.274138 s | 0.275091 s | +0.000953 s |
| Retained payload bytes | 961,065 | 1,179,757 | +22.76% |
| Median SQLite file size | 1,667,072 B | 1,875,968 B | +12.53% |
| Median job-save wall time, 3 runs | 4.753572 s | 3.656043 s | 23.09% lower |

Ticket 160 measured a 2,154,496-byte SQLite file for the inline baseline on this
fixture; the v3 file was 278,528 bytes smaller. The detailed Ticket 160 results
are in `ticket-160-shared-bars-size-evaluation.md`.

## Read and identity checks

Read timings include database access and the existing verification work. Median
per-call times were:

| Read method | Shared-market v2, gzip 9 | Shared-market v3, gzip 1 |
| --- | ---: | ---: |
| `get_research_search_job` | 0.007513 s | 0.007497 s |
| `get_research_search_trial_artifact` | 0.033531 s | 0.036025 s |
| `get_research_search_trial_exact_bar_range` | 0.077243 s | 0.074368 s |

The three job-save samples were 4.753572, 4.951460, and 4.723562 s for v2;
v3 samples were 3.558472, 3.656043, and 4.254214 s. Read totals by store run
(v2 → v3) were:

- `get_research_search_job`: `[0.008946, 0.007513, 0.007157]` → `[0.007497, 0.006725, 0.007900]` s.
- `get_research_search_trial_artifact`: `[1.412384, 1.284755, 0.971730]` → `[1.201647, 1.215607, 1.790974]` s.
- `get_research_search_trial_exact_bar_range`: `[1.322321, 1.242681, 1.275545]` → `[1.093693, 1.329496, 2.131553]` s.

Per-run totals varied, especially on the v3 third run. The read paths therefore
show no consistent end-to-end gain. Result IDs and artifact IDs were equal
between formats, and all 16 trials expanded exactly.

Focused behavior tests also confirmed that new v3 artifacts use the v2 storage
marker, corrupted market bytes fail through both the performance artifact and
exact-range readers, previous shared v2 artifacts remain readable, and inline
v1 exact bars remain readable. Integrity hashes and identity checks remain in
place at write and read boundaries.

The sample is bounded format evidence rather than a production Search family
capacity forecast: the completed-trial fixture has some configuration and
summary fields outside the 16 canonical replays. The timing comparison is
specific to this environment and workload.

## Verification

- `PYTEST_DISABLE_PLUGIN_AUTOLOAD=1 pytest -o addopts= -p no:cacheprovider -s -v gridlab-studio/tests/test_ticket160_shared_market_bars.py` — **4 passed** in 9.76 s. Five existing Pydantic, Starlette, and FastAPI deprecation warnings were reported.
- Ruff on the three changed backend modules, the focused test module, and the measurement tool — **passed**.
- All 16 v2 and v3 trial records were read back and expanded during each of the three store runs per format; result/artifact ID parity passed.

## Evidence identity

| Source | SHA-256 |
| --- | --- |
| `gridlab-studio/backend/research_artifacts.py` | `ca38ca2df9823f9ab9cc354adf927400a9ebfb42b102ec9b3622cb85795616e7` |
| `gridlab-studio/backend/research_shared_market_bars.py` | `21ae7a8073cdf5bf6fbc6ed60f6c5b8cc126fa8ba47f0ef4420079909701c990` |
| `gridlab-studio/backend/studio_runs.py` | `9217af0582ffaedc5c490ffef6ef54e9d235e100db2d568329fe6e3ed47949a7` |
| `gridlab-studio/tests/test_ticket160_shared_market_bars.py` | `f80277c40f3ee01402a237c7ede9c1bdaef6ba32f7339e6713c64113debbd2be` |
| `tools/measure_ticket160_shared_bars.py` | `54b8a2a5d7286cc752e7f7f61b8201b58eeb80c0f3c5c3a8e758d1dd704ffe4c` |
| `tools/measure_ticket162_artifact_encoding.py` | `99102a7c0a8912704a03b3848693db571236626337b36a36bdc40679923ea347` |
