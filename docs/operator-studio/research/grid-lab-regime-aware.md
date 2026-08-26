# Grid Lab: regime-aware configuration

This page describes the current **Regime aware** option in [Grid Lab](grid-lab.md). It is a research configuration: the backend classifies past observations, evaluates guarded transitions, and emits evidence. It does not place online orders or grant Operations authority.

![Dynamic regime-aware Grid Lab](../images/grid-lab.png "Grid Lab configuration and dynamic regime-aware replay")

The backend's effective configuration, schema versions, fingerprints, and validation response are authoritative. The values below describe constraints and semantics, not a second source of defaults.

## Current backend defaults

The following values come from the current versioned backend contracts. They are the starting point shown by the Studio, not recommended trading values. Always confirm the **effective configuration** preview because a later schema version can deliberately change them.

| Block | Current schema | Current defaults |
|---|---|---|
| Adaptation | `regime-adaptation-config/v2` | Rolling range; lookback `100` bars; range ATR multiplier `2.0`; spacing ATR multiplier `1.0` |
| Indicators | `regime-indicators/v2` | Fast/slow EMA `21/42`; slope lookback `5`; RSI period `14` with up/down thresholds `60/40`; ADX period `14` with enter/exit `25/20`; ATR period `14`; volatility window `20`; high-volatility percentiles `0.80/0.65`; ATR-percent confirmation `0.01` |
| Gates | `regime-gates/v3` | Persistence `5` bars; minimum epoch age `120` bars; cooldown `120` bars; minimum centre shift `0.5` ATR; minimum width change `0.10` |
| Actions | `regime-action-policy/v1` | Normal and high-volatility ranges allow hold/buy/sell; trend up allows hold/buy/reduce-only sell; trend down allows hold/reduce-only sell; uncertain allows hold only |

`0.01` is a fraction equal to 1%; `0.10` is a fraction equal to 10%. Percentile values also use the `0..1` scale.

## Dataset, range, and strict readiness

Grid Lab starts with a symbol, one backend-owned dataset, and a selected range. The selection response carries `dataset_identity`, `range_identity`, `readiness`, and `strict_replay`.

| Control/state | Units and valid values | Effect and evidence consequence |
|---|---|---|
| Dataset | Backend dataset identity; not a display name | Binds the replay to admitted bytes, quality findings, and provenance. A different identity is a different evidence input. |
| Range | Start/end timestamps and backend range identity | Binds the calendar being replayed. It must be selected from the dataset's offered ranges. |
| Strict replay | Boolean, on/off | When on (the current UI starts on), submission requires `readiness = ready`; incomplete continuity is rejected. When off, the selector can expose a pending selection, but the resulting evidence must not be treated as strict verified replay. |
| Readiness | `ready`, `pending`, `blocked`, or `unavailable` | `ready` permits strict submission. `pending` means the range is not yet verified; `blocked` means a disqualifying quality/readiness condition; `unavailable` means no usable selection. |

Data analysis may describe checksum-valid official rows while reporting gaps or malformed exclusions. That descriptive capability does not turn a range into strict replay input. See [Data](data.md) and [Getting started](../getting-started.md).

## Adaptation mode context

The Grid Lab form exposes three mutually exclusive contexts:

| Mode | Semantics | Regime fields |
|---|---|---|
| `fixed` | One grid plan for the replay; the ladder never moves. | Not submitted. Regime configuration is forbidden. |
| `legacy_price_drift` | Legacy adaptive price-drift behavior without regime classification. | Not submitted. Legacy adaptive fields are used instead. |
| `regime_aware` | Past-only classifier plus guarded transitions and state-specific action permissions. | Required and submitted as `regime-adaptation-config/v2`. Legacy adaptive fields must remain at their defaults. |

In regime-aware mode, `adaptive=true` and legacy adaptive fields are invalid combinations. In fixed mode, explicit legacy adaptive values are also invalid. These are backend model constraints, not merely UI conventions. Use [Compare](compare.md) or Grid Lab's baseline comparison to form a research hypothesis about the three modes; a baseline is not a recommendation.

## Range policy and spacing

The regime form deliberately keeps both range-policy parameters visible, but only one range policy reads its corresponding parameter. The effective configuration preview identifies the active and ignored field.

| Field | Units / constraints | Active when | What it affects; directionality and interactions |
|---|---|---|---|
| `range_policy = rolling` | `rolling` or `atr` | Rolling | Uses the highest and lowest close in the trailing `range_lookback_bars` window. A longer lookback generally makes bounds slower and wider; a shorter one responds sooner and can rebase more often. `range_atr_multiplier` is inactive and ignored. |
| `range_lookback_bars` | Whole bars; integer `>= 1` | Rolling | Minimum full history required before the first candidate range. It controls the Donchian-style window, not transition cooldown or epoch age. It is inactive under ATR, though it remains present in the submitted regime block. |
| `range_policy = atr` | `rolling` or `atr` | ATR | Uses `center ± range_atr_multiplier × ATR`; center is the past-only fast EMA when available, otherwise the current close. Wider multiplier increases candidate range width and may reduce bound pressure; narrower multiplier makes changes more sensitive. |
| `range_atr_multiplier` | Positive number (`> 0`) in ATR multiples | ATR | Half-width of the ATR-derived candidate range. `range_lookback_bars` is inactive and ignored. ATR uses the classifier's `atr_period`. |
| `spacing` | Existing grid choice: `arithmetic`, `geometric`, or `atr` | Always, but its ATR parameter is conditional | Arithmetic spaces prices additively; geometric spaces by ratio; ATR spacing derives rung distance from volatility. |
| `spacing_atr_multiplier` | Positive number (`> 0`) in ATR multiples | `spacing = atr` | Scales ATR rung spacing. Larger values spread rungs and reduce rung density; smaller values pack them closer. It does not change the candidate range. The UI still requires it in regime-aware configuration so the effective backend config is explicit; it is ignored for arithmetic/geometric spacing. |

The first candidate grid is not built from a partial window: rolling range waits for the complete lookback; ATR range waits for sufficient ATR history and a positive ATR. If the candidate bounds are invalid or fewer than two positive rungs remain, the candidate is unavailable and the run fails or remains blocked rather than inventing a grid.

## Advanced classifier fields

The classifier emits one snapshot per valid candle with EMA, slope, RSI, ADX, ATR, ATR percentage, volatility percentile, warm-up/missing flags, a state, and a reason. All periods are bars in the selected replay interval; the current UI explains them as 1-minute bars for the standard Grid Lab input.

| Field | Units / constraints | What it affects and trade-off |
|---|---|---|
| `fast_ema_period` | Integer `>= 2`; must be `< slow_ema_period` | Fast trend reference and range center in ATR policy. Smaller responds sooner/noisier; larger is slower/smoother. |
| `slow_ema_period` | Integer `>= 2`; must exceed fast EMA | Slow trend reference. Larger relative separation can require a more sustained move before directional evidence agrees. |
| `ema_slope_lookback` | Integer `>= 1`; must be `< fast_ema_period` | Past-only fast-EMA slope window. Longer smooths slope; shorter reacts sooner. |
| `rsi_period` | Integer `>= 2` | RSI evidence for directional classification. Shorter is more reactive; longer is steadier. |
| `rsi_trend_up_threshold` | RSI scale `0..100`; must exceed down threshold | Minimum RSI evidence for trend-up. Raising it makes entry harder; lowering it admits weaker momentum. |
| `rsi_trend_down_threshold` | RSI scale `0..100`; must be `<` up threshold | Maximum RSI evidence for trend-down. Lowering it makes down classification harder; raising it narrows the neutral band. |
| `adx_period` | Integer `>= 2` | ADX smoothing. Shorter reacts faster; longer delays changes. |
| `adx_trend_enter_threshold` | Non-negative ADX value | Strength required to enter a trend. Raising it makes trend entry more selective. |
| `adx_trend_exit_threshold` | Non-negative; must be `<` enter threshold | Lower exit threshold creates hysteresis: a trend remains sticky until strength falls further. |
| `atr_period` | Integer `>= 2` | ATR used for volatility, ATR range, center-shift gate, and ATR spacing. Shorter follows current volatility; longer smooths it. |
| `volatility_window` | Integer `>= 2` | Window used to rank `atr_pct` into a percentile. Longer makes the percentile slower to adapt to a new volatility distribution. |
| `high_volatility_enter_percentile` | Percentile `0..1`; must exceed exit percentile | Range-state entry threshold. Raising it requires more extreme relative volatility. |
| `high_volatility_exit_percentile` | Percentile `0..1`; must be `<` enter percentile | Exit threshold. The separation provides high-volatility hysteresis; lowering it can keep the state longer. |
| `high_volatility_atr_pct_threshold` | Optional non-negative fraction; blank/`null` disables | Additional confirmation for entering high volatility. A positive threshold requires both relative percentile and ATR percentage evidence; it can reduce false entries but can also leave the state in normal range more often. |

The backend also records schema/classifier versions in snapshots and the effective configuration fingerprint. The UI's displayed backend defaults are not reproduced here because they can change with the backend configuration contract.

## Five adaptation states versus nine analytical cells

These are different axes and must not be conflated:

* The **five adaptation states** are the action-policy states: `RANGE_NORMAL`, `RANGE_HIGH_VOLATILITY`, `TREND_UP`, `TREND_DOWN`, and `UNCERTAIN`. They are mutually exclusive execution states produced by the bar-by-bar classifier.
* The **nine analytical regime cells** belong to Evidence & audit's panel/regime artifact: analytical combinations of trend label and volatility label used to report coverage and robustness. A cell may be unobserved without meaning the classifier failed. See [Evidence & audit](evidence-audit.md).

`UNCERTAIN` is fail-closed for new exposure. Warm-up, missing/non-finite values, and insufficient indicator history produce uncertain evidence rather than a guessed state.

## Transition gates and decision order

The pure transition decision evaluates the following evidence in order. A transition requires all required gates below, while `center_shift` and `width_change` combine into an OR material-change gate.

| Gate / field | Units / relation | Pass condition and consequence |
|---|---|---|
| `enter_persistence` / `persistence_bars` | Bars; integer `>= 1` | Latest raw state streak is at least the threshold. Prevents one-bar classifier noise from triggering a transition. |
| `exit_persistence` | Derived state change | Prior confirmed state differs from the newly confirmed state after persistence processing. Without a confirmed change, the decision holds. |
| `minimum_epoch_age` / `minimum_epoch_age_bars` | Bars; integer `>= 0` | Current grid plan epoch has existed for at least the threshold. This is not a candle warm-up and not the post-transition cooldown. |
| `cooldown` / `cooldown_bars` | Bars since last **activated** transition; integer `>= 0` | Prevents immediate repeated transitions. Requests and blocked attempts do not reset this clock. |
| `minimum_center_shift_atr` | Positive ATR multiples | Proposed center movement divided by current ATR meets the threshold. Requires a positive current ATR. |
| `minimum_range_width_change_fraction` | Positive fraction | Absolute proposed/current width change meets the threshold. |
| `material_change` | Derived OR | Center-shift **or** width-change gate passes; both are not required. |
| `state_permissions` | Action set for confirmed state | Requested action is allowed and additional directional safety rules pass. `TREND_DOWN` blocks downward bound shifts; `UNCERTAIN` blocks non-hold exposure. |

Decision outcome is then `BLOCK_EXPOSURE` when permission fails, `HOLD` for an explicit hold or unsatisfied gates, or `REQUEST_TRANSITION` when the requested action is transitioning and every gate passes. A reduce-only sell is not itself a range-rebuilding transition.

## Action policy

The backend supplies the canonical action vocabulary and ordering. Each state must have a non-empty allowed set; invalid actions are rejected and duplicate/order variations are canonicalized for identity.

| Action | Effect |
|---|---|
| `hold` | Places no new orders; preserves existing obligations without changing exposure. |
| `exposure_increasing_buy` | Permits new buy orders that increase base-asset exposure. |
| `exposure_increasing_sell` | Permits sell orders that increase exposure on the sell side of the ladder. |
| `reduce_only_sell` | Permits sell-only reduction; never rebuilds or extends the grid plan. |

Each of the five adaptation states has its own allowed-action field: `range_normal_allowed_actions`, `range_high_volatility_allowed_actions`, `trend_up_allowed_actions`, `trend_down_allowed_actions`, and `uncertain_allowed_actions`. Narrowing a set can block requested actions and therefore produce `BLOCK_EXPOSURE`; widening it permits more action paths and changes the action-policy fingerprint. It does not bypass the other transition gates.

!!! warning "Existing obligations still matter"
    `hold` means no new orders; it does not erase already-created inventory or paired-order obligations. A permission block can cancel active exposure-increasing buys and continue managing exits. Spot inventory accounting and reduce-only enforcement still limit what a sell can execute; an allowed action is permission, not a guaranteed fill.

## Warm-up, hysteresis, epochs, orders, and cycles

Classifier warm-up is the maximum history requirement among the EMA, slope, RSI, ADX, ATR, and volatility windows. During warm-up the snapshot remains evidence-bearing but is not a confident basis for new regime behavior. The rolling range separately requires a complete range window; ATR range separately requires enough ATR history and a positive ATR.

Hysteresis exists at two levels: indicator thresholds use separate enter/exit levels for ADX and high volatility, and `persistence_bars` requires a sustained raw state before confirmation. After confirmation, epoch age, activated-transition cooldown, material geometry change, and state permissions guard a new plan.

When a transition is requested, the strategy records a transition and creates a new **grid plan epoch** only through the guarded state machine. Existing managed orders are cancelled/replaced according to the transition path; fills that arrive while a transition is pending are retained as late-fill evidence. The accounting layer continues to track base holdings, quote holdings, grid inventory, paired rung sells, fees, and cycle obligations. A terminal disposal remains a separate boundary and is not a grid cycle.

## Failure and blocked conditions

Expect a blocked or failed run when any of the following holds:

- selected dataset/range is not strict-ready while strict replay is enabled;
- regime fields are missing, violate relational validation, or combine incompatible adaptation modes;
- warm-up/insufficient history prevents a candidate range or ATR;
- candidate bounds are non-positive, inverted, or produce fewer than two positive rungs;
- permissions block the requested action, especially in `UNCERTAIN` or downward-bound movement during `TREND_DOWN`;
- epoch age, cooldown, persistence, or material-change gates are not satisfied;
- a durable job is cancelled, loses its status connection, or fails in the backend.

These states are evidence and diagnostics, not prompts to loosen gates until a run appears successful.

## Durable run and resulting evidence

**Review run configuration** asks the backend for the effective request before execution. **Run backtest** creates a dedicated durable Grid Lab run job. Its status and result remain in Grid Lab; it is not an Experiments record in the Runs view and not an adaptive job in Research jobs.

On completion, inspect these backend-owned sections:

| Evidence section | What it tells you |
|---|---|
| Submitted/effective configuration | The exact requested and accepted configuration plus both identities. Differences show backend normalization or resolution. |
| Dataset selection and snapshot | The dataset/range identities, readiness decision, and exact replay input. |
| Engine evidence | Bars, interval boundaries, initial quote allocation, final equity, fees, metrics, benchmarks, curves, trades, rejections and terminal disposal state. |
| Indicator snapshots | Per-bar EMA, slope, RSI, ADX, ATR, ATR%, volatility percentile, warm-up/missing flags, raw state and reason. |
| Epochs | Every proposed, blocked, failed or activated grid plan epoch and its range/rungs. |
| Transition evidence | Raw and confirmed states, streak, requested action, every gate's observed value/threshold/reason, cancellations, late fills, reconciled holdings and activation result. |
| Warnings | Advisory economic findings such as tight spacing or thin spacing margin. These warnings do not by themselves reject a run. |
| Provenance | Whether every required evidence section was computed and which sections, if any, remain unverified. Zero transitions can still be a genuinely computed result. |

Do not judge the adaptive policy from net return alone. Relate it to fees, completed paired cycles, drawdown, inventory at the terminal boundary, transition frequency, blocked actions, warnings, and the fixed/legacy baselines.

## Fixed and legacy baseline comparison

Grid Lab can submit comparison jobs for `fixed` and `legacy_price_drift` using the same dataset/range and anchor configuration. The comparison removes the regime block for the baseline payload and preserves the declared replay identity. Compare net result with completed paired-cycle evidence, drawdown, fees, transitions, and terminal/safety outcomes; do not attribute all price exposure to the adaptive policy.

### Research hypotheses (not recommendations)

* Hypothesis: increasing `persistence_bars` may reduce transition churn while delaying adaptation to genuine state changes.
* Hypothesis: `range_policy=atr` with a larger range multiplier may reduce width oscillation in a volatility shock but leave more capital away from price.
* Hypothesis: a larger `minimum_center_shift_atr` may reduce replacement frequency while allowing more stale grid geometry.
* Hypothesis: removing exposure-increasing actions from `RANGE_HIGH_VOLATILITY` may reduce new exposure during shocks but also reduce completed paired-cycle activity.

Test one declared change at a time, retain the configuration and dataset identities, and inspect the backend artifact rather than treating a single higher return as proof. For the surrounding workflow, see [Regime-aware research](../workflows/regime-aware-research.md), [Data](data.md), and [Evidence & audit](evidence-audit.md).
