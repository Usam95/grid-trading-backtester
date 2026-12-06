# Ticket 157 — Search progress write evaluation

## Decision

The Ticket 136 report is not enough for this ticket's measurement gate: its
SQLite probe covers claim/seal operations, but not frequent durable Search
progress heartbeats, cancellation polling, or restart recovery. A bounded
synthetic lifecycle probe was therefore run against a temporary SQLite store.
It found material per-message overhead, so Search progress writes are now
coalesced at a 500 ms interval, with immediate phase-change and completion
flushes. Cancellation polling remains independent at 250 ms.

This is a storage and lifecycle finding only. It does not qualify production
Search capacity, economic performance, or any Paper, Testnet, or live use.

## Method and environment

- Source baseline: `86859df` (current main when Ticket 157 was claimed).
- Windows 11, Python 3.12.10, SQLite 3.49.1, AMD64 Family 25 Model 116.
- A temporary database was populated with the Ticket 64 synthetic Search job
  fixture, claimed, then sent 300 lifecycle heartbeat events. No worker pool,
  production Search, archive data, or strategy execution was used.
- The SQL-count run assigned 10 ms logical event spacing (100 Hz); it did not
  sleep between events. A separate untraced run sent 300 sequential
  heartbeats to measure per-call latency without SQL trace instrumentation.
- The progress-message shape matched the worker's `{kind, worker_id, job_id,
  ordinal, completed, total}` message. Its serialized size was 138 bytes
  minimum and median, 139 bytes maximum, 41,445 bytes total over 300 messages.

## Before coalescing

| Measure | Result |
| --- | ---: |
| Durable heartbeat events | 300 |
| `BEGIN IMMEDIATE` / `COMMIT` transactions | 300 / 300 |
| Lifecycle `UPDATE` statements | 300 |
| `SELECT` statements in traced run | 6,000 |
| Expanded lifecycle `UPDATE` SQL bytes | 434,903 |
| All expanded SQL trace bytes | 1,914,503 |
| SQLite file size before / after | 446,464 / 446,464 bytes |

The unchanged database file size is not a measure of physical bytes written.
SQL trace byte counts are expanded statements captured by SQLite, not disk I/O.
The repeated store construction accounts for many of the traced reads.

The untraced per-heartbeat latency distribution, including store opening,
lifecycle reads, transaction, and close, was:

| Median | P95 | P99 | Maximum | Sum of 300 calls |
| ---: | ---: | ---: | ---: | ---: |
| 16.236 ms | 38.857 ms | 647.086 ms | 1,124.767 ms | 10,413.994 ms |

A separate SQL-traced run measured median 26.475 ms, P95 63.785 ms, P99
88.428 ms, and maximum 309.039 ms. Because tracing changes timing and Windows
tail latency varied between runs, the traced timings are reported separately
and are not used to claim a speedup.

## After coalescing

The service retains only the newest progress payload and writes it when 500 ms
have elapsed. The first progress update flushes immediately; a phase change
flushes immediately; trial-result updates flush immediately; and both the
sequential replay `finally` path and process-pool `finally` path flush the last
pending update on completion or failure.

A 300-event synthetic sequence with 10 ms logical spacing produced seven
`BEGIN IMMEDIATE`, seven `COMMIT`, and seven lifecycle `UPDATE` statements,
including the completion flush. The final durable state was `REPLAYING`,
300/300 work completed, with checkpoint `bar-300`. This reduces heartbeat
transactions from 300 to 7 (97.7%) for that bounded 100 Hz sequence. The
focused regression test asserts these counts against the temporary store.

At lower event rates, each event still writes when the prior flush is at least
500 ms old. A phase transition or completion does not wait for the cadence.
Progress callbacks remain synchronous, so a failed heartbeat still surfaces to
the owning worker instead of being silently dropped.

## Lease, cancellation, and recovery

- The service claims Search jobs with a 300-second lease. With recurring
  progress events, the configured flush cadence is 0.5 seconds. The longest
  untraced heartbeat call observed was 1.125 seconds; cadence plus that
  observed call time is about 1.625 seconds, leaving about 298.375 seconds of
  nominal lease margin. This is an observed synthetic margin, not a hard
  real-time guarantee.
- Cancellation continues to use `_CancellationStatusPoller` at its existing
  250 ms interval; progress events do not coalesce cancellation reads. The
  coordinator handles progress writes and poller calls serially, so a slow
  SQLite write can delay the next poll by that write's duration. The longest
  untraced progress write observed was 1.125 seconds, and coalescing reduces
  how often that synchronous work occurs without changing its per-write tail.
  In a separate synthetic cancellation probe, cancellation was observed at
  326.330 ms after the request; the cancellation write took 28.176 ms and the
  first status read took 16.556 ms. That probe did not inject a concurrent slow
  progress write, so it is not a worst-case cancellation bound. The job reached
  `CANCELLED` after the next poll.
- The lifecycle probe read progress 90 and its checkpoint after reopening the
  database in 2.541 ms, then reclaimed a job after a simulated 31-second
  expiration of the store's default 30-second test lease (attempt count 2).
  The service itself uses a 300-second claim lease. Existing Ticket 72 focused
  tests also cover restart reattachment and cancellation/heartbeat races.
- Terminal sealing/finalization took 47.521 ms in the synthetic probe and
  ended `COMPLETED`, `SEALED`, progress 100.

## Verification

Focused command:

```powershell
python -m pytest gridlab-studio/tests/test_ticket157_coalesce_search_progress.py `
  gridlab-studio/tests/test_ticket68_research_progress.py::test_engine_reports_bounded_bar_progress_without_changing_result `
  gridlab-studio/tests/test_ticket68_research_progress.py::test_search_heartbeat_persists_work_rate_and_renews_lease `
  gridlab-studio/tests/test_ticket72_lightweight_progress.py -q
```

Result: **11 passed**. Ruff and `git diff --check` passed for the changed
service and test files.

Two other Ticket 68 tests failed both on the feature branch and unchanged main:
`test_store_does_not_rebuild_schema_on_every_request` (three schema statements
were observed on reopen) and
`test_canonical_search_executor_receives_progress_callback` (its fixture was
rejected for Search-family identity incompatibility before invoking the
callback). They are outside the changed files and were not part of the focused
passing command.

The measurements are synthetic lifecycle evidence, not production traffic.
They do not estimate strategy outcomes or authorize Search capacity.
