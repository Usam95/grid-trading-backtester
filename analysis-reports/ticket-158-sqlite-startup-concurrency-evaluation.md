# Ticket 158 — SQLite startup and concurrency evaluation

## Decision

The Ticket 136 report does not supply these measurements: it excluded schema
initialization, concurrent readers/writers, and interrupted migration recovery.
Ticket 158 therefore used bounded temporary SQLite databases. The measurements
do not justify changing the store's `DELETE` journal mode, `FULL` synchronous
setting, 30-second busy timeout, or lack of an application retry loop.

The measurements did reveal that the ready-schema path issues three
`CREATE ... IF NOT EXISTS` statements on each open for Ticket 16's candidate
evidence table and indexes. Those statements produced no explicit
`BEGIN`/`COMMIT` statements and had no material measured latency effect, but
contradicted the documented read-only fast path and an existing focused test.
The readiness check now includes that table and both indexes. A missing object
falls through to the existing idempotent bootstrap; a complete schema takes a
read-only path. WAL and synchronous policy remain unchanged.

No production database, Search job, or strategy execution was used. This report
does not qualify Search capacity, economics, or trading authority.

## Method and environment

- Baseline revision: `d8ba04b` (main after Ticket 157 integration); verification
  and the post-change ready-path measurement used the Ticket 158 branch.
- Windows 11, Python 3.12.10, SQLite 3.49.1, AMD64 Family 25 Model 116.
- Fresh startup: ten separate new temporary SQLite file paths in one warmed
  Python process. The timing separates `sqlite3.connect` from the remainder of
  `SqliteStudioRunStore` construction; this is not a cold process or cold disk
  benchmark.
- Populated startup and contention: temporary databases with 500 rows in
  `studio_backtest_runs`, each containing an 8,192-character synthetic payload
  string. The database file was 4,747,264 bytes (about 4.75 MB).
- SQL trace byte totals are expanded statement text, not physical bytes written.
  Database file size is not a measure of write amplification.
- Interrupted migration runs used the Ticket 74 one-trial synthetic fixture and
  its committed migration checkpoints. No production evidence was read.

## Startup and schema work

| Startup case | Samples | Connection open median | Remaining construction median | Total median | P95 total | Maximum |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| Fresh empty database | 10 | 1.075 ms | 313.542 ms | 314.815 ms | 323.210 ms | 327.715 ms |
| Populated 4.75 MB database, before change | 15 | 0.999 ms | — | 5.530 ms | 6.559 ms | 6.756 ms |
| Populated 4.75 MB database, after change | 15 | 0.575 ms | — | 2.746 ms | 3.213 ms | 3.369 ms |

The fresh bootstrap traced 32 `CREATE TABLE`, 19 `CREATE INDEX`, 5 migration
ledger `INSERT`, 7 `SELECT`, 7 `PRAGMA`, one transaction, and 27,410 expanded
SQL bytes. It ran no `ALTER TABLE` statements. Its approximately 314.8 ms
one-time setup is separate from the repeated ready-schema path.

Before the fix, the populated ready path traced 18 `SELECT`, 3 `PRAGMA`, one
no-op table create, and two no-op index creates. It issued no `BEGIN`, `COMMIT`,
or `INSERT`; SQL trace text totaled 3,347 bytes. After the fix it traced 19
`SELECT`, 3 `PRAGMA`, and zero `CREATE`, `ALTER`, `INSERT`, `BEGIN`, or `COMMIT`
statements; SQL trace text totaled 2,650 bytes. The paired pre-change
measurement that skipped only the three no-op DDL statements changed median
open time from 2.712 ms to 2.652 ms, too small to call a latency improvement.
The change restores the intended read-only schema path and removes DDL from
normal opens; it does not claim a startup speedup.

For a 4.75 MB database missing the Ticket 16 candidate table, the old fast path
repaired it with three DDL statements in 17.393 ms. A pre-change in-memory
simulation of the new readiness guard sent the same database through the full
idempotent bootstrap in 22.847 ms, with 51 create statements, one migration
ledger insert, one transaction, and 25,700 expanded SQL bytes. All 500
`studio_backtest_runs` rows remained present. This is a one-time compatibility
path for an incomplete older schema; the new focused regression test repeats
table and each index removal and verifies that bootstrap repairs them without
changing stored rows or duplicating migration ledger entries.

## Current SQLite policy and contention

The store configures `journal_mode=DELETE`, `synchronous=FULL` (`2`), and
`busy_timeout=30000` ms. The Python SQLite connection timeout is also 30 seconds.
The store has no application-level retry loop; lock waiting is provided by
SQLite's busy handler.

| Bounded temporary lock case | Measurement |
| --- | ---: |
| Uncontended `BEGIN IMMEDIATE` wait, 100 transactions | median 0.042 ms; P95 0.056 ms; max 0.166 ms |
| Uncontended update statement, 100 transactions | median 0.009 ms; P95 0.014 ms; max 0.081 ms |
| Uncontended commit, 100 transactions | median 0.013 ms; P95 0.015 ms; max 0.029 ms |
| Uncontended complete transaction | median 0.064 ms; P95 0.085 ms; max 0.266 ms |
| Reader holds a read transaction for about 30 ms; writer commit wait | median 44.404 ms; P95 44.734 ms; max 46.897 ms |
| Writer holds `BEGIN IMMEDIATE` for about 30 ms; second writer begin wait | median 50.274 ms; P95 71.734 ms; max 75.171 ms |

The reader did not delay `BEGIN IMMEDIATE` materially; it delayed writer commit
under the current rollback-journal policy. A second writer waited and then
committed under the configured 30-second timeout. No busy errors occurred in
these 30 ms lock cases. A separate connection configured with a 15 ms busy
timeout did return `database is locked` after 50.452 ms; the longer observed
time reflects Windows scheduling granularity, not an application retry.

Opening the store while a writer held the same short lock took a median 2.559
ms with the current no-op DDL helper and 2.869 ms with that helper skipped in an
in-memory control. It did not wait for the writer in either case. These short
synthetic holds do not represent a production workload; they provide no reason
to switch to WAL or weaken synchronous durability.

## Interrupted migration and restart recovery

The Ticket 74 migration was interrupted after each committed checkpoint:
`source-preserved`, `artifact-sealed`, `artifact-verified`,
`artifacts-verified`, and `job-compacted`. Reopening and resuming completed all
five runs. The SHA-256 and exact source payload string matched the preserved
source; each recovery ended with one sealed artifact and a compact job payload.
Reopen plus recovery times were 80.470, 82.604, 66.388, 67.684, and 43.564 ms
(median 67.684 ms; maximum 82.604 ms). These are single-trial fixture timings,
not migration throughput estimates.

## Verification

Focused command:

```powershell
python -m pytest gridlab-studio/tests/test_ticket158_sqlite_startup.py `
  gridlab-studio/tests/test_ticket157_coalesce_search_progress.py `
  gridlab-studio/tests/test_ticket68_research_progress.py::test_store_does_not_rebuild_schema_on_every_request `
  gridlab-studio/tests/test_ticket72_lightweight_progress.py::test_lifecycle_schema_records_its_forward_migration `
  gridlab-studio/tests/test_ticket72_lightweight_progress.py::test_restart_reattaches_compact_progress_and_materializes_stale_state `
  gridlab-studio/tests/test_ticket74_embedded_result_contract.py -q
```

Result: **18 passed**. Ruff and `git diff --check` passed for the changed store
and test files. The focused startup test verifies a fresh ready schema emits no
schema DDL and that missing table/index objects route through bootstrap while
preserving a stored row and the migration ledger.

All findings come from bounded synthetic temporary databases. Fresh Search
remains fail-closed; there is no capacity or economic qualification here.
