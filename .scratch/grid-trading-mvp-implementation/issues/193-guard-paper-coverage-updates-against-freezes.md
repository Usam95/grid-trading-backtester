# 193 — Guard Paper coverage updates against concurrent freezes

Type: runtime correctness / Paper decision-ready coverage
Status: resolved
Label: ready-for-agent
Blocked by: None

## Observed failure

The first local Paper shakedown after Ticket 191 failed with
`ValueError: coverage clock regressed` while applying a durable disabled
boundary. Ticket 191 serializes runner threads and polls before updating
coverage, but an external SQLite writer can commit a freeze between that poll
and `PaperGridCoverage.observe`. The freeze's authoritative `observed_at` is
captured before its commit, so the next boundary poll may deliver a timestamp
earlier than the observation already counted.

The compact failed-run summary proves the run received a terminal disabled
boundary and failed in `pause_coverage_at_freeze`; it does not retain the reason
that caused the freeze. This is separate from the delayed Binance aggregate
reconciliation issue in Ticket 192.

## Acceptance criteria

- [x] Before advancing per-grid Paper coverage, the SQLite Paper runner
  serializes its durable-boundary read and coverage update against another
  writer committing a freeze boundary.
- [x] The guard is released immediately after the boundary read and coverage
  update; it does not hold a database transaction across market processing,
  network calls, or order dispatch.
- [x] If the external freeze writer wins first, the runner observes the durable
  boundary before updating coverage. If the coverage guard wins first, the
  external writer records its boundary after the guarded observation.
- [x] The authoritative durable boundary timestamp remains unchanged; no
  freshness, dispatch, or Paper duration limits are weakened.
- [x] A deterministic concurrent-writer regression proves no coverage clock
  regression and verifies exact active, paused, and unready coverage totals.
- [x] The focused Paper runner and isolated-runtime tests pass.

## Boundaries

- Do not clamp, relabel, or replace the durable boundary timestamp.
- Do not add a persistent SQLite transaction around the run or market batch.
- Do not weaken market freshness, admission, or dispatch safety.
- Do not change Azure resources or deployment state.
- Keep failed local run cleanup scoped to the exact run and preserve compact
  summaries.

## Answer

The Engineering Paper runtime now exposes a short SQLite write-intent guard.
The Binance runner holds it only while polling committed operating boundaries
and applying the associated market-observation coverage update. An external
freeze writer therefore either commits first and is observed before coverage
advances, or waits until the guarded observation completes and records its
boundary afterward. The durable timestamp remains authoritative; freshness,
dispatch, and Paper duration limits are unchanged.

The deterministic runner regression interleaves an external freeze writer with
coverage advancement and verifies the exact result: 1000 ms active, 0 ms
paused, and 1000 ms unready. The isolated-runtime regression proves a second
SQLite writer cannot acquire its write lock during the guarded section.

Verification: `python -m pytest
gridlab/tests/test_ticket108_binance_runner.py -q` passed (30 tests);
`python -m pytest gridlab/tests/test_ticket21_online_runtime.py -q` passed (29
tests); Ruff and `git diff --check` passed. This closes the local concurrency
defect. The one-hour and three-hour Paper duration runs remain operational
validation and are not claimed complete here.

