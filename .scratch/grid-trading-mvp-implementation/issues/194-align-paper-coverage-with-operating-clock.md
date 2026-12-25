# 194 — Align Paper coverage with the durable operating clock

Type: runtime correctness / Paper decision-ready coverage
Status: claimed
Label: ready-for-agent
Blocked by: 193

## Observed failure

The first local Paper run on the merged Tickets 192/193 release failed after
84,340 ms of active coverage with `ValueError: coverage clock regressed` while
applying a durable freeze boundary. The release included Ticket 193's SQLite
write-intent guard, so this is not the read/update interleaving that ticket
addresses.

The Paper campaign passes `PaperClock.now` to the market runner. That clock is
calibrated against Binance server time. Durable operating boundaries instead
record host UTC and host monotonic time. Coverage start and observation values
therefore can be ahead of the later authoritative freeze timestamp by the
calibrated clock offset, even when SQLite writers are serialized. The failed
run's retained summary has 46,234 capture positions, no runtime incidents, zero
service restarts, and a 686,936,064-byte effective memory reserve. Its exact
run directory and database rows were removed by the authorized monitor after
the compact summary was saved.

This clock-domain diagnosis must be proved with a deterministic regression
before it is treated as the cause.

## Acceptance criteria

- [x] A deterministic runner regression reproduces the exact coverage-clock
  regression with a calibrated market clock offset and a durable freeze, even
  while the Ticket 193 writer guard is active.
- [x] Paper coverage start, observation, freshness-pause, and finish timestamps
  use the calibrated runner clock. A durable freeze's monotonic instant is
  projected into that domain for the coverage pause.
- [x] Binance-calibrated time remains authoritative for market freshness and
  safety evaluation; no freshness, dispatch, or Paper duration limit changes.
- [x] Durable boundary timestamps remain authoritative and are neither clamped
  nor relabeled.
- [x] Regression coverage verifies exact active, paused, and unready totals.
- [x] The focused Paper runner and isolated-runtime tests pass.
- [ ] A local Paper shakedown reaches a clean terminal result without a
  coverage-clock regression. The one-hour and three-hour duration runs remain
  separate operational validation.

## Answer

`BinanceOperatingInterval.domain_time_at_monotonic` projects the durable
boundary's monotonic instant into the runner's calibrated clock domain before
pausing Paper coverage. The durable UTC value still ends the operating interval
unchanged. A regression with a 30-second clock offset fails before this mapping
and passes after it, including an active Ticket 193 boundary guard.

Focused verification passed: the complete Ticket 108 runner module, the
Ticket 21 isolated-runtime module, Ruff on the changed Python files, and
`git diff --check`. The local Paper shakedown remains pending.

## Boundaries

- Do not alter the calibrated Paper clock used by market freshness and safety.
- Do not clamp or relabel durable boundary timestamps.
- Do not weaken market freshness, admission, or dispatch safety.
- Do not change Azure resources or deployment state.
- Keep failed local run cleanup scoped to the exact run and preserve compact
  summaries.
