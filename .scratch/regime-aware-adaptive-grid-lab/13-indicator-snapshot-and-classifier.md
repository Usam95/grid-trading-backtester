# REGIMEGRID-13 — Past-only indicator snapshot and regime classifier

## Status

`resolved`

## Blocked by

`11-typed-configuration-contract.md`

## Can run in parallel with

`12` non-execution UI work, `18` unit-test scaffolding

## Objective

Implement the execution-oriented, past-only indicator snapshot and deterministic regime classifier.

## Regime states

`RANGE_NORMAL`, `RANGE_HIGH_VOLATILITY`, `TREND_UP`, `TREND_DOWN`, `UNCERTAIN`.

## Inputs

- Fast/slow EMA relationship.
- EMA slope.
- RSI state.
- ADX directional strength.
- ATR and ATR percentage.
- Past-only volatility percentile.
- Warm-up and missing-value status.

## Acceptance criteria

- No decision at bar `t` reads candles after `t`.
- Classifier evidence includes values, state, reason, and warm-up status.
- Conflicting or insufficient signals produce `UNCERTAIN`.
- Classifier version is recorded.
- Existing research regime classification remains separate.

## Required tests

- No-lookahead property test.
- Clear range, high-volatility, uptrend, and downtrend fixtures.
- Conflicting-indicator fixture.
- Warm-up and missing-data tests.
- Determinism test.

## Done when

The engine can explain the classified state at every eligible bar using only information available at that bar.

## Answer

Implemented in `gridlab/src/gridlab/indicators/regime.py` (new), exported
via `gridlab/src/gridlab/indicators/__init__.py`. `classify_regime_snapshots`
consumes a `Sequence[Candle]` and a ticket-11 `RegimeIndicatorConfig`,
computing fast/slow EMA (slow = 2x fast period), EMA slope, RSI, ADX, ATR,
ATR%, and a past-only volatility percentile purely from a causal single
forward pass with running state (RMA/EMA recurrences) — no future-index
access anywhere in the loop. Produces a `RegimeIndicatorSnapshot` per bar
recording schema/classifier version, all indicator values, `warmup`,
`missing_values`, `state`, and a human-readable `reason`. Classification
requires simultaneous trend/RSI/ADX or flat/low-ADX range agreement;
multiple simultaneous candidates or missing/insufficient history both
fail closed to `UNCERTAIN`. This module is intentionally separate from
`gridlab/src/gridlab/research/regime_classifiers.py` (research-panel
classifier) per the ticket's explicit non-scope. No changes were made to
`gridlab/src/gridlab/api/facade.py` or `gridlab/src/gridlab/data/source.py`
this time (the scope-creep boundary flagged after ticket 11 held).

New tests: `gridlab/tests/test_ticket13_regime_snapshot.py` (11 tests) —
a no-lookahead property test (`classify_regime_snapshots(candles[:i+1])`
truncation must equal the full-run result at index `i`, parametrized over
trend-up/range/conflicting fixtures), fixture-based tests asserting
`TREND_UP`/`TREND_DOWN`/`RANGE_NORMAL`/`RANGE_HIGH_VOLATILITY` are reached
under their respective synthetic candle series, a conflicting-signal
fixture asserting fail-closed `UNCERTAIN`, warm-up-window and
missing/non-finite-candle fixtures both asserting fail-closed `UNCERTAIN`,
and a determinism test (identical input twice produces identical output).

### Independent verification (orchestrator)

- Diff review: confined to `gridlab/src/gridlab/indicators/regime.py`
  (new), `indicators/__init__.py` (additive export list only) and the new
  test file. No repeat of the ticket-11 scope-creep pattern (no changes
  to `facade.py`, `data/source.py`, or unrequested learning artifacts).
- `pytest gridlab/tests/test_ticket13_regime_snapshot.py -v` — 11/11
  passed.
- Full suite `pytest gridlab/tests/ gridlab-studio/tests/ -q` — 561
  collected, 2 pre-existing skips, 0 failures (confirmed by counting
  result characters directly since the captured log's final summary line
  was lost to a redirection buffering quirk; the dot/skip tally is exact
  and matches the pre-existing skip count from prior full-suite runs).
- Removed two stray untracked artifacts left over from earlier
  verification runs in this session (`pytest-full.log`,
  `analysis-reports/adaptive-grid-experiment-441e95df-analysis.html`) —
  both were test-execution side effects (log redirection leftovers and a
  Playwright-driven real backend experiment run), not user-authored work.
