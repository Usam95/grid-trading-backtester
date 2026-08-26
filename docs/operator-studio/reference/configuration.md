# Configuration reference

Studio configuration is backend-owned and versioned. The browser validates obvious field errors and previews a request, but the backend owns admissibility and the effective configuration. Keep the returned configuration identity with every result; equal-looking browser fields do not establish equal identity.

## Experiments configuration

| Group | Field | Meaning |
|---|---|---|
| Mode | Production replay / Synthetic sandbox | Choose verified stored candles or a generated scenario. Synthetic results are orientation evidence only. |
| Market & data | Symbol and scenario or verified range | Declares the market and exact input series. Production mode mirrors the backend-selected dataset and continuous verified range. |
| Grid setup | Initial quote capital | Quote asset supplied to the evaluation boundary. Do not call this ambiguous value “cash.” |
| Grid setup | Seed base inventory (%) | Share of starting capital converted into initial base holdings so a neutral Spot grid can sell from the beginning. |
| Grid setup | Fixed / Adaptive grid | Fixed uses one range for the replay; Adaptive derives and recentres ranges using past observations. |
| Fixed grid | Absolute prices / % around start price | Enter lower and upper prices directly or derive symmetric bounds around the replay-start price. |
| Grid setup | Configured rung prices | Number of prices in the grid plan. The current browser accepts whole numbers from 2 through 500; backend validation remains authoritative. |
| Grid setup | Spacing | Arithmetic or geometric placement for a fixed range. Adaptive configuration exposes its own range and spacing policies. |
| Grid setup | Fixed quote per order | Quote asset allocated to each order/rung submission. |
| Costs | Maker and taker fee fractions | Fractions applied by canonical execution accounting; for example, `0.001` means 0.1%. |
| Safety | Global stop-loss fraction | Declared global safety boundary. Research execution cannot enable leverage, shorting, Paper, Testnet, or live operation. |

## Grid Lab configuration

Grid Lab adds a dedicated durable replay contract and three explicit adaptation modes:

| Mode | Behaviour |
|---|---|
| Fixed | One grid plan for the complete replay. |
| Legacy price drift | Moves the range using the legacy drift policy without regime classification. It exists as a comparison baseline, not as the canonical adaptive design. |
| Regime aware | Uses past-only classification, guarded transitions, and backend-owned action policies to create successive grid plan epochs. |

All modes declare a dataset symbol, backend-provided range, and **Require strict replay readiness** choice. Strict readiness requires continuous, checksum-valid candles for the entire selected range.

### Regime policy essentials

| Field | Meaning |
|---|---|
| Range policy | `Rolling` derives the effective range from past bars; `ATR` derives its half-width from ATR. |
| Range lookback | Past bars used by Rolling range policy. |
| Range ATR multiplier | ATR multiples used as half-width by ATR range policy. |
| Spacing ATR multiplier | Controls ladder spacing in ATR units. |

### Advanced classifier configuration

These fields define the past-only regime observation contract:

- fast and slow EMA periods plus EMA-slope lookback;
- RSI period and trend-up/trend-down thresholds;
- ADX period plus trend-enter and lower trend-exit thresholds;
- ATR period and volatility window;
- high-volatility enter and lower exit percentiles;
- optional high-volatility ATR-percent confirmation threshold.

The different enter/exit thresholds provide hysteresis. They should not be interpreted as a prediction or a guarantee of a profitable grid plan epoch.

### Transition policy

| Field | Meaning |
|---|---|
| Persistence (bars) | Number of consecutive candle observations required before a state change can qualify. |
| Minimum age (bars) | Minimum age of the current grid plan epoch. |
| Cooldown (bars) | Minimum bars since the last activated transition. |
| Minimum center shift (ATR multiples) | Smallest meaningful centre change; either this or the width-change gate can justify a transition. |
| Minimum range-width change (fraction) | Smallest meaningful width change; either this or the centre-shift gate can justify a transition. |

### Expert action policy

The policy declares allowed backend actions separately for five adaptation states: `RANGE_NORMAL`, `RANGE_HIGH_VOLATILITY`, `TREND_UP`, `TREND_DOWN`, and `UNCERTAIN`. The uncertain state is fail-closed. Action permissions can allow grid placement, restrict the system to exposure-reducing actions, or suspend new placement while preserving existing obligations.

## Evidence and selection configuration

- Chronological validation uses eight folds and a common `250 USDT` validation allocation; random cross-validation is disallowed.
- Cross-market robustness declares the production panel, analysis interval, regime-coverage contract and adverse-execution stresses. Its nine analytical regime cells are not the same concept as Grid Lab's five adaptation states.
- Candidate selection currently uses deterministic seed `18018`, trial budget `32`, the exact two upstream validation results, their dataset identities and a development-only bounded search space. The backend owns multiple-testing checks, hard gates, ranking and rejection reasons.

Canonical terms: `base holdings`, `quote holdings`, `grid inventory`, `grid allocation`, `grid plan epoch`, `paired rung sell`, and `terminal disposal`.
