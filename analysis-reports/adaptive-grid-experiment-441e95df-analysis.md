# Adaptive-grid experiment audit: XRPEUR run `441e95df-73c5-4280-8405-ec6a4370df13`

**Audited:** 2026-08-03  
**Dataset:** checksum-verified Binance Spot production `XRPEUR` 1-minute candles, 2022-01-01 through 2023-02-28; 610,560 candles.  
**Artifact:** `gridlab-studio/.studio/studio.sqlite3`, table `studio_backtest_runs`.

## Executive conclusion

This run did **not** recenter based on EMA, RSI, ADX, or a market-regime classifier. It used a rolling price range plus a mechanical price-drift trigger. The current behavior is more accurately described as a **rolling Donchian-style grid with drift-triggered teardown and rebuild**, not a regime-aware adaptive grid.

The submitted configuration was:

```text
adaptive = true
range_policy = rolling
lookback = 100 bars
recenter_drift_frac = 0.25
levels = 12
spacing = arithmetic
atr_period = 14
atr_mult = 2.0
filter = none / NoFilter
```

There were 2,298 total grid-plan epochs: one initial epoch and **2,297 recenter events**.

## Exact reset rule

For the active plan with lower bound `L`, upper bound `U`, and width `W = U - L`, the current candle close `P` triggers a rebuild when:

```text
P > U + 0.25 × W
or
P < L - 0.25 × W
```

The check is made on every bar. When it fires, the strategy captures existing order tags, emits `cancel_all`, computes a replacement range and ladder, seeds replacement orders, and records a new epoch. There is no cooldown, minimum epoch age, persistence requirement, hysteresis, or regime-confirmation gate.

The initial epoch was:

```text
bar 99 · 2022-01-01 01:39 UTC
range 0.7302 → 0.7485 EUR
```

That implies approximate trigger thresholds of `0.753075 EUR` above and `0.725625 EUR` below. The replacement range is calculated only after the trigger; it is not continuously moving the live ladder.

## Why the frequency was so high

The rolling policy uses the minimum and maximum of the last 100 candle closes. It is a short window for 1-minute data, and it can become narrow. Across this run:

- minimum epoch width: `0.0010 EUR`;
- 10th-percentile width: `0.0035 EUR`;
- median width: `0.0079 EUR`;
- maximum width: `0.0944 EUR`.

With a `0.0010 EUR` range, the 25% drift margin is only `0.00025 EUR`. Ordinary short-term movement can therefore cross the trigger. The observed intervals support this explanation:

- minimum interval: 1 minute;
- median interval: 61 minutes;
- mean interval: 265.7 minutes;
- 90th percentile: 637 minutes;
- 323 of 2,297 intervals were 5 minutes or less;
- 1,145 were 60 minutes or less.

This is frequent cancel-and-replace behavior, not a confirmed regime transition.

## Were EMA, RSI, ATR, or ADX used?

The backend precomputed ATR, EMA, trend EMA, ADX, RSI, and rolling high/low values. However, indicators being computed does not mean they influenced this decision.

For this run:

- `roll_low` and `roll_high` determined replacement bounds;
- ATR did not determine the range because `range_policy` was explicitly `rolling`;
- `atr_mult=2.0` was therefore irrelevant to this reset path;
- EMA did not determine the center or reset;
- RSI did not determine the reset;
- ADX did not determine the reset;
- no trend, regime, or RSI entry filter was configured.

EMA, ADX, and RSI exist as optional entry filters. Those filters control whether new orders are allowed; they do not control when the grid recenters. The separate research regime classifier is used for research attribution/evidence, not for this adaptive execution path.

## Performance diagnosis

| Metric | Result |
|---|---:|
| Starting quote allocation | 10,000 EUR |
| Final equity | 2,825.21 EUR |
| Net return | -71.75% |
| Maximum drawdown | -72.32% |
| Completed trades | 67,198 |
| Trades/day | 158.49 |
| Win rate | 42.32% |
| Profit factor | 0.626 |
| Average trade P&L | -0.1067 EUR |
| Average round-trip result | -24.89 bps |
| Fees paid | 5,386.60 EUR |
| Fee drag | 53.87% of starting capital |
| Sharpe | -4.85 |
| Buy-and-hold final equity | 4,919.75 EUR |
| DCA final equity | 8,065.08 EUR |

The strategy was in the market for approximately 99.93% of the run. It also recorded 223 insufficient-base order rejections. The likely interaction was:

1. the neutral grid remained exposed almost continuously;
2. no trend/regime filter stopped new exposure during adverse movement;
3. the grid repeatedly rebuilt around rolling extrema;
4. tight arithmetic spacing generated excessive fills;
5. fees and adverse inventory movement overwhelmed grid-cycle income.

At the median epoch width, approximate rung spacing was only `0.0079 / 11 ≈ 0.00072 EUR`. That leaves limited room for two-sided fees, conservative candle execution, and adverse movement.

## What a true regime-aware reset would require

The intended design should be an explicit past-only pipeline:

```text
past candles
  → EMA relationship / slope
  → RSI state
  → ADX or volatility state
  → regime classification
  → persistence over N bars
  → minimum epoch age / material-change gate
  → inventory and safety checks
  → guarded grid-plan epoch transition
```

For example, a robust MVP could classify `RANGE_NORMAL`, `RANGE_HIGH_VOLATILITY`, `TREND_UP`, `TREND_DOWN`, or `UNCERTAIN`; require the classification to persist; block additional exposure in `TREND_DOWN`; and require cancellation, late-fill reconciliation, inventory accounting, and replacement activation to complete as one guarded transition.

That is materially different from the current question answered by the engine:

> Has price moved sufficiently outside the current grid?

The desired question is:

> Has the market entered a different, confirmed regime that justifies a new grid plan?

## Evidence-quality note

The durable run specification and provenance identify this as real manifested Binance production history. One generated UI insight says “This run used SYNTHETIC data,” which contradicts the durable artifact and should be treated as a presentation/insight-generation defect.

## Recommended follow-up experiments

Keep dataset, dates, fees, starting allocation, and order size constant while comparing:

1. static arithmetic grid;
2. rolling range with minimum epoch age and cooldown;
3. rolling range plus ADX regime filter;
4. rolling range plus EMA directional filter;
5. rolling range plus RSI entry gate;
6. true regime-aware adaptation with persistence and guarded transitions.

Each result should report recenter count, epoch-duration distribution, epoch widths, rung spacing, cancelled orders, late fills, insufficient-inventory rejections, exposure by regime, fee-to-gross-edge ratio, and out-of-sample performance by contiguous time block.

## Primary source references

- `gridlab/src/gridlab/strategy/grid.py`: adaptive policy selection, recenter check, cancellation, rebuild, and epoch recording.
- `gridlab/src/gridlab/strategy/policies/range.py`: rolling and ATR range definitions.
- `gridlab/src/gridlab/strategy/policies/recenter.py`: exact drift trigger.
- `gridlab/src/gridlab/api/facade.py`: indicator enrichment and rolling-window construction.
- `gridlab/src/gridlab/strategy/policies/filters.py`: optional EMA, ADX, and RSI filters.
- `gridlab/src/gridlab/research/regime_classifiers.py`: separate research regime classification.
- `docs/domain/trading-engine/CONTEXT.md`: intended regime-aware adaptation and guarded epoch semantics.
- `gridlab-studio/.studio/studio.sqlite3`: durable result and epoch evidence for this run.
