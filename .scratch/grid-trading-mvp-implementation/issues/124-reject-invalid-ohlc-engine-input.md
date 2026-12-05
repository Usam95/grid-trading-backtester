# 124 — Reject invalid OHLC at the engine input boundary

**Type:** correctness / input integrity / canonical replay

**Blocked by:** None

**Status:** ready-for-agent

**Source:** CR-10, new finding N2; confirmed against local `main` SHA
`399fbf9a5879e25309c69c2be486e634ff4f76e0`.

## Why this ticket exists

`Candle` and `InMemoryDataSource` accept caller-provided OHLC without
validation, and `BacktestEngine.run` consumes the general `DataSource`
protocol. Archive admission validates its own data, but arbitrary direct data
sources can bypass it.

With one candle O/H/L/C `100/90/110/200`, a 0.5 long bootstrap, and initial
quote 1000, current main completes the run, buys 5 base @100, and marks final
equity at the impossible close 200, reporting 1500. Expected: reject before
bootstrap or result construction. This is separate from Ticket 100's fix to
the latency transform, which corrected one producer of invalid rows.

## Acceptance criteria

- [ ] Validate every candle consumed at the earliest shared engine input seam
      for `low <= open <= high` and `low <= close <= high`.
- [ ] Reject invalid input with deterministic `ValueError` identifying the
      candle index, before strategy preparation, bootstrap, fills, or result
      evidence.
- [ ] Preserve valid candles and archive-admission behavior.
- [ ] A direct `InMemoryDataSource` regression with O/H/L/C `100/90/110/200`
      fails against current main and raises before any bootstrap fill after the
      fix.

## Files and verification

- Change: `gridlab/src/gridlab/engine/engine.py` or its earliest shared input
  validation seam.
- Test: focused engine regression only.
- No full suites, production replay, benchmark, or holdout access.
