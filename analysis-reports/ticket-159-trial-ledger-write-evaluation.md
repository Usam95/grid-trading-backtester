# Ticket 159 — Durable Search trial ledger write evaluation

## Decision

Ticket 136's report does not contain the measurement needed for Ticket 159: it
probes one job and one trial, but does not show how one-trial claim/seal writes
scale with ledger size. Ticket 159 therefore ran its own bounded evaluation.
The baseline measurement shows that trial claim and seal rewrote a summary whose
serialized size grew from about 4 KB at one trial to 508 KB at 512 trials. The
embedded-result seal also rewrote the detailed job payload. These writes are
material and grow with the number of trials, so the normalized per-trial ledger
change is warranted.

## Method

- Baseline: `d62f56335327739e468a7ba1c9aeac94fe952e4c` (`main`), before Ticket
  159. Post-change: `codex/ticket-159-normalized-search-trials`.
- Environment: Python 3.12.10, SQLite 3.49.1, Windows 11.
- Synthetic ledgers contained 1, 64, or 512 pending trials. Each point ran three
  times in both `artifacts` and legacy `embedded` storage modes. The reported
  values are medians.
- Each run saved a temporary SQLite store, claimed the job, then measured one
  trial claim and one seal using the same Ticket 57 synthetic result fixture.
  No Search execution, market data, or production archive was used.
- A SQLite trace callback counted DML statements, measured expanded SQL bytes,
  and timed each `BEGIN` to `COMMIT`. DML bytes include SQL text and its expanded
  values. Summary and payload sizes are UTF-8 bytes from the stored JSON. SQLite
  page-count deltas measure database allocation during each operation.
- A separate long-running Ticket 154 pytest process and the Studio backend were
  active on the shared workstation during timing. Treat absolute timings as
  indicative; statement counts, stored JSON sizes, and the absence of summary
  and payload DML after the change are the stronger evidence.

## Claim/seal latency

Each cell is total call time / transaction time in milliseconds.

| Storage | Trials | Baseline claim | After claim | Baseline seal | After seal |
|---|---:|---:|---:|---:|---:|
| Artifacts | 1 | 12.134 / 3.398 | 11.372 / 2.982 | 15.543 / 6.407 | 15.602 / 5.999 |
| Artifacts | 64 | 14.923 / 5.915 | 13.773 / 4.568 | 19.786 / 9.512 | 17.837 / 7.829 |
| Artifacts | 512 | 505.311 / 91.621 | 23.177 / 14.528 | 42.498 / 28.597 | 32.607 / 20.945 |
| Embedded | 1 | 12.634 / 3.600 | 11.662 / 3.083 | 14.116 / 5.127 | 15.143 / 4.383 |
| Embedded | 64 | 15.401 / 5.554 | 14.603 / 5.747 | 22.247 / 10.334 | 18.936 / 5.518 |
| Embedded | 512 | 40.952 / 26.925 | 23.876 / 13.031 | 84.055 / 61.843 | 65.962 / 14.664 |

The baseline 512-trial artifact claim call was much slower than its transaction
interval and neighboring points, consistent with the shared-host timing caveat.
The after-change total call time still grows with ledger size because status and
detail reads validate trial rows; embedded sealing also reloads the legacy
detail view after commit. This ticket bounds durable writes, not all read or
response-materialization work.

## DML and serialized data

Each entry is `DML statement count / expanded DML SQL bytes` for one operation.

| Storage | Trials | Baseline claim | After claim | Baseline seal | After seal |
|---|---:|---:|---:|---:|---:|
| Artifacts | 1 | 2 / 7,527 | 2 / 4,357 | 11 / 17,135 | 11 / 13,946 |
| Artifacts | 64 | 2 / 69,378 | 2 / 4,368 | 11 / 78,988 | 11 / 13,959 |
| Artifacts | 512 | 2 / 511,407 | 2 / 4,379 | 11 / 521,019 | 11 / 13,972 |
| Embedded | 1 | 2 / 7,514 | 2 / 4,350 | 4 / 21,389 | 2 / 6,735 |
| Embedded | 64 | 2 / 69,365 | 2 / 4,361 | 4 / 206,923 | 2 / 6,746 |
| Embedded | 512 | 2 / 511,394 | 2 / 4,372 | 4 / 1,532,991 | 2 / 6,757 |

All measured operations used one transaction. Before Ticket 159, each claim and
seal wrote the full result-free summary. In embedded mode, sealing also wrote
the full job payload. After Ticket 159, claims and seals issued no DML against
`studio_research_search_job_summaries` or `studio_research_search_jobs` at any
ledger size. Artifact sealing still performs 11 DML statements to publish and
bind the immutable artifact; those writes are independent of ledger length.
Embedded sealing writes the changed trial row and lifecycle row only.

| Storage | Trials | Baseline summary JSON after claim | After summary JSON | After trial-ledger JSON after claim |
|---|---:|---:|---:|---:|
| Artifacts | 1 | 4,119 bytes | 3,130 bytes | 977 bytes |
| Artifacts | 64 | 65,959 bytes | 3,141 bytes | 62,744 bytes |
| Artifacts | 512 | 507,977 bytes | 3,152 bytes | 504,304 bytes |
| Embedded | 1 | 4,113 bytes | 3,124 bytes | 977 bytes |
| Embedded | 64 | 65,953 bytes | 3,135 bytes | 62,744 bytes |
| Embedded | 512 | 507,971 bytes | 3,146 bytes | 504,304 bytes |

After claim/seal, total database allocation grew by zero bytes at all measured
sizes in both versions; existing SQLite pages were reused. In the after-change
run, the job payload JSON stayed unchanged during claim and seal. Embedded
result JSON is stored alongside its normalized trial row, where detail readers
can overlay it for legacy compatibility.

## Behavior and verification

- Legacy result-free summaries remain readable without eager payload rewrites;
  the first durable mutation can populate normalized trial rows. The internal
  `_normalized_trial_count` summary marker lets status, bounded Results reads,
  and inventory readers reject missing or partial normalized ledgers even when
  valid legacy jobs have fewer trials than their planned budget.
- A restart/resume test verifies a stale running trial returns to pending and a
  completed embedded result remains readable after another trial is claimed
  and sealed.
- Cancellation tests verify unfinished artifact trials are materialized and a
  cancelled job cannot be revived after restart.
- Artifact identity is checked from the normalized trial row after sealing;
  the artifact projection remains readable. The restart/cache-hit artifact test
  also passes.
- Focused Ticket 159 tests: **5 passed**. Focused lifecycle, schema-readiness,
  cancellation, artifact, migration, progress, startup, and inventory tests
  exited successfully. Ruff and `git diff --check` passed.
- The Ticket 75 overlapping-plan reuse test fails on this feature branch and on
  unchanged `main` for the same reason: its generated synthetic plan is
  invalid before the ledger code runs. It is not counted as reuse evidence;
  the Ticket 73 restart/cache-hit artifact test is the passing reuse check.

These are synthetic persistence and fixture tests. They do not measure Search
capacity, profitability, or Paper/Testnet/live readiness. Fresh production
Search remains fail-closed.
