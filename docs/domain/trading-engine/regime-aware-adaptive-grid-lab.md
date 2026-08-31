# Regime-aware Adaptive Grid Lab

Consolidated documentation for REGIMEGRID-10 through REGIMEGRID-18 and the
post-audit tight-spacing warning addendum.

## Research-only boundary

Grid Lab is a backtest/replay workflow only. It does not add Paper, Testnet, or
live trading authority, and it does not prove future profitability.

## Regime-state vocabulary

Source: `gridlab/src/gridlab/indicators/regime.py` and ticket 13.

| State | Meaning |
| --- | --- |
| `RANGE_NORMAL` | Flat, low-ADX range regime with low ATR percentage and low volatility percentile. |
| `RANGE_HIGH_VOLATILITY` | Range regime with the same flat/low-ADX core, but elevated ATR percentage and volatility percentile. |
| `TREND_UP` | Fast EMA above slow EMA, positive EMA slope, RSI at or above the uptrend threshold, and ADX at or above the trend threshold. |
| `TREND_DOWN` | Fast EMA below slow EMA, negative EMA slope, RSI at or below the downtrend threshold, and ADX at or above the trend threshold. |
| `UNCERTAIN` | Warm-up, missing data, insufficient history, or conflicting signals; fail closed. |

## Past-only classifier rules

Source: ticket 13.

- The classifier is causal: bar `t` only uses candles `0..t`.
- EMA, RSI, ADX, ATR, and volatility percentile are updated with one-bar
  recurrences; no future candle is read.
- Warm-up is explicit. With the default indicator configuration, the classifier
  does not leave warm-up until enough past bars exist for the slowest required
  signal window.
- Missing or non-finite candle values set `missing_values=True` and force
  `UNCERTAIN`.
- Ambiguous signal sets also fail closed to `UNCERTAIN`.
- `UNCERTAIN` is not a soft “maybe”; it is the no-exposure state used when the
  evidence is incomplete or contradictory.

### Classifier state machine (v2)

Source: ticket 13 hysteresis update.

- `TREND_UP`
  - Enter from any other state when:
    - `ema_relationship == "fast_above_slow"`
    - `ema_slope > 0`
    - `rsi >= rsi_trend_up_threshold`
    - `adx >= adx_trend_enter_threshold`
  - Remain if the previous raw state was `TREND_UP` and:
    - `ema_relationship == "fast_above_slow"`
    - `ema_slope > 0`
    - `adx >= adx_trend_exit_threshold`
  - The remain branch drops the RSI requirement; any EMA relationship or slope reversal breaks stickiness immediately.
  - Otherwise re-evaluate the bar fresh.
- `TREND_DOWN`
  - Enter from any other state when:
    - `ema_relationship == "fast_below_slow"`
    - `ema_slope < 0`
    - `rsi <= rsi_trend_down_threshold`
    - `adx >= adx_trend_enter_threshold`
  - Remain if the previous raw state was `TREND_DOWN` and:
    - `ema_relationship == "fast_below_slow"`
    - `ema_slope < 0`
    - `adx >= adx_trend_exit_threshold`
  - The remain branch drops the RSI requirement; any EMA relationship or slope reversal breaks stickiness immediately.
  - Otherwise re-evaluate the bar fresh.
- `RANGE_HIGH_VOLATILITY`
  - Enter from any other state when the range core holds:
    - `ema_relationship == "flat"`
    - `abs(ema_slope) <= 0.01`
    - `adx < adx_trend_enter_threshold`
    - `volatility_percentile >= high_volatility_enter_percentile`
    - and, if configured, `atr_pct >= high_volatility_atr_pct_threshold`
  - Remain if the previous raw state was `RANGE_HIGH_VOLATILITY` and:
    - the range core still holds, and
    - `volatility_percentile >= high_volatility_exit_percentile`
  - The exit check intentionally uses only the percentile; ATR% is not rechecked
    on exit so the volatility hysteresis band stays simple and operator-visible.
  - Otherwise re-evaluate the bar fresh.
- `RANGE_NORMAL`
  - Enter when the range core holds and `volatility_percentile <
    high_volatility_enter_percentile`.
  - No separate hysteresis band is applied; the state is simply the range-core
    fallback when high-volatility entry does not trigger.
- `UNCERTAIN`
  - Returned for warm-up, missing values, insufficient indicator history, or
    conflicting candidates.
- The EMA flat-band constants (`_EMA_RELATION_FLAT_BAND` and
  `_EMA_SLOPE_FLAT_BAND`) remain a separate “flat vs directional” test. They are
  not the hysteresis thresholds.

## 1-minute bar interpretation

- The engine treats each `1m` candle as the atomic decision unit.
- Bar index `t` means the decision can only depend on information available at
  bars `0..t`.
- The regime-aware strategy prepares the full past-only snapshot series once,
  then evaluates transitions from bounded state as bars arrive; it does not
  copy or rescan a snapshot prefix during replay. The pure history-prefix
  evaluator remains available for differential characterization. The
  no-lookahead test in Ticket 13 verifies that truncating the input at `t`
  yields the same snapshot at `t` as the full series.

## Configuration field reference

Source: ticket 11 and `gridlab/src/gridlab/config/regime.py`.

### `RegimeIndicatorConfig`

| Field | Default | Meaning | Safety implication |
| --- | --- | --- | --- |
| `schema_version` | `regime-indicators/v2` | Version tag for the indicator block. | Lets the backend reject mismatched contract assumptions. |
| `fast_ema_period` | `21` | Fast EMA period. | Drives trend sensitivity and warm-up length. |
| `slow_ema_period` | `42` | Slow EMA period. | Must exceed the fast EMA period so the trend relationship is meaningful. |
| `ema_slope_lookback` | `5` | Lookback for fast-EMA slope. | Short lookback reacts faster; too small increases noise. |
| `rsi_period` | `14` | RSI period. | Contributes to trend confirmation and warm-up. |
| `rsi_trend_up_threshold` | `60.0` | Minimum RSI for `TREND_UP` entry. | Higher values demand stronger upside momentum. |
| `rsi_trend_down_threshold` | `40.0` | Maximum RSI for `TREND_DOWN` entry. | Lower values demand stronger downside momentum. |
| `adx_period` | `14` | ADX smoothing period. | Controls trend-strength confirmation. |
| `adx_trend_enter_threshold` | `25.0` | ADX required to enter a trend state. | Higher values require stronger directional strength. |
| `adx_trend_exit_threshold` | `20.0` | ADX required to remain in a trend state. | Lower than the enter threshold to create hysteresis. |
| `atr_period` | `14` | ATR period. | Controls range/volatility sensitivity. |
| `volatility_window` | `20` | Past-only window for ATR% percentile. | Shapes the high-volatility gate. |
| `high_volatility_enter_percentile` | `0.8` | Percentile required to enter `RANGE_HIGH_VOLATILITY`. | Higher values require more extreme realized volatility. |
| `high_volatility_exit_percentile` | `0.65` | Percentile required to remain in `RANGE_HIGH_VOLATILITY`. | Lower than the enter percentile to create hysteresis. |
| `high_volatility_atr_pct_threshold` | `0.01` | Optional ATR% confirmation for high-volatility entry. | Set `None` to disable this extra confirmation check. |

### `RegimeGateConfig`

| Field | Default | Meaning | Safety implication |
| --- | --- | --- | --- |
| `schema_version` | `regime-gates/v3` | Version tag for the gate block. | Prevents silent contract drift. |
| `persistence_bars` | `5` | Required raw-state persistence before a regime change is trusted. | Filters one-bar noise across the selected candle interval. |
| `minimum_epoch_age_bars` | `120` | Minimum age, in bars, before another transition is allowed. | Prevents immediate churn on short-lived epochs. |
| `cooldown_bars` | `120` | Post-transition cooldown, counted from the last activated transition. | Prevents repeated transitions on adjacent bars. |
| `minimum_center_shift_atr` | `0.5` | Minimum center movement, measured in ATR multiples, for a material rebasing. | Prevents tiny center drifts from triggering a transition. |
| `minimum_range_width_change_fraction` | `0.1` | Minimum fractional change in range width for a material rebasing. | Prevents trivial width tweaks from triggering a transition. |

The definitions and interactions of these gates are described in the
stabilization section below.

### Stabilization concepts and their code parameters

These controls keep noisy or small classifier changes from repeatedly replacing
the active grid plan epoch. The owning definitions of grid adaptation state,
grid plan epoch, and grid epoch transition are in the
[trading-engine glossary](CONTEXT.md). Two related configuration models exist
in the code:

- **Implemented:** the connected Grid Lab model under `gridlab.config.regime`
  uses bars as its decision clock.
- **Accepted design:** the canonical `AdaptationPolicy` under
  `gridlab.canonical` uses domain-time durations and also represents
  state-dependent width and upward-shift limits. Its domain model exists in
  code, but its integration into the Grid Lab execution path is not proven.

The names and units are not interchangeable. The canonical model remains
disconnected from the Grid Lab execution path in the REGIMEGRID-10–18 epic, so
a canonical field must not be presented as an active Grid Lab control until
that seam is wired.

| Concept | Connected Grid Lab parameter(s) | Canonical `AdaptationPolicy` parameter(s) |
| --- | --- | --- |
| Confirmation | `persistence_bars` | `confirmation_count` |
| Hysteresis | `adx_trend_enter_threshold` / `adx_trend_exit_threshold`; `high_volatility_enter_percentile` / `high_volatility_exit_percentile` | `hysteresis` |
| Minimum residence time | `minimum_epoch_age_bars` | `minimum_epoch_residence` |
| Cooldown | `cooldown_bars` | `transition_cooldown` |
| State-dependent grid width | Not exposed; range geometry is selected globally by `range_policy`, `range_lookback_bars`, and `range_atr_multiplier` | `normal_width`, `high_volatility_width`, `maximum_width` |
| Bounded upward shift | Not exposed; `trend_up_allowed_actions` is an action-permission list, not a shift limit | `maximum_upward_shift` |

#### Confirmation

Confirmation requires repeated, mutually consistent classification evidence
before the engine trusts a new grid adaptation state. In Grid Lab,
`persistence_bars=N` means the same raw candidate state must appear on `N`
consecutive completed bars before it becomes the confirmed state. An isolated
bar or an alternating sequence therefore cannot trigger a grid epoch
transition.

The canonical model expresses the same general principle with
`confirmation_count`: the last required confirmation records must all identify
the state being selected. This regime confirmation is distinct from indicator
confirmation such as RSI, ADX, or the optional ATR% check. Indicator
confirmation determines whether one observation qualifies for a candidate
state; canonical regime confirmation determines whether enough consistent,
time-ordered confirmation records exist to trust that candidate. It does not
by itself require a minimum elapsed duration or spacing between records.

#### Hysteresis

Hysteresis makes entry and exit conditions different so a value moving near one
threshold does not repeatedly flip the state. Grid Lab implements this with
separate enter and lower exit thresholds for ADX trend strength and the
high-volatility percentile. For example, ADX can require `25` to enter a trend
but need to fall below the `20` remain threshold before the trend loses its
stickiness. The exact state-specific exceptions remain those documented in the
classifier state machine above: an EMA direction reversal breaks trend
stickiness immediately, and `RANGE_NORMAL` has no separate hysteresis band.

The canonical `hysteresis` ratio instead lowers the applicable trend threshold
while the prior decision is already `TREND_UP` or `TREND_DOWN`. Hysteresis and
confirmation complement one another but are not synonyms: hysteresis changes
the boundary for leaving a state, while confirmation requires consistent
observations before accepting a state.

#### Minimum residence time

Minimum residence time is the minimum period for which the current grid plan
epoch must remain active before another epoch may replace it. Grid Lab calls
this `minimum_epoch_age_bars`; with the default `120` on one-minute candles, the
epoch must be at least 120 completed bars old. The canonical model calls it
`minimum_epoch_residence` and measures it as an injected domain-time duration.

Residence time does not make a classifier state more or less valid. The engine
may continue to observe and confirm a new state while the epoch is too young,
but the residence gate records a no-action until the current epoch reaches the
configured minimum age.

#### Cooldown

Cooldown is the minimum separation after a successful transition before a
second transition may activate. Grid Lab's `cooldown_bars` counts from the last
activated transition; a request, hold, or blocked attempt does not restart the
clock. The canonical `transition_cooldown` similarly measures domain time from
the last completed transition.

Residence and cooldown answer different questions. Residence measures the age
of the currently active epoch. Cooldown measures elapsed time since the last
successful epoch change. They often start together, but can differ when no
successor epoch was activated or when attempts were blocked.

#### State-dependent grid width

State-dependent grid width means that the confirmed adaptation state selects
the target range width rather than every state sharing one width rule. In the
canonical model, `RANGE_HIGH_VOLATILITY` selects `high_volatility_width`; all
other states use `normal_width`; and the result is capped by `maximum_width`.
The configuration invariant requires:

```text
normal_width <= high_volatility_width <= maximum_width
```

Widths are ratios around the derived reference center. Widening changes the
grid geometry; it does not authorize an increase in fixed quote principal.

The connected Grid Lab path does not currently implement state-selected target
widths. Its rolling or ATR range policy derives one candidate range for every
state. `minimum_range_width_change_fraction` is only a material-change gate on
the difference between the current and proposed widths; it is not a
state-dependent width setting. The current material-change policy uses OR
semantics: either this width-change threshold or `minimum_center_shift_atr` may
justify a new grid plan epoch; both need not pass. These thresholds are global,
not per-state overrides.

#### Bounded upward shifts

A bounded upward shift permits a confirmed `TREND_UP` decision to move the
candidate grid center upward without allowing an unlimited chase of price. The
canonical model represents the limit as the ratio `maximum_upward_shift` and
currently derives the center as:

```text
shifted_center = reference_price * (1 + maximum_upward_shift)
```

It then derives the lower and upper range around that center and clips them to
the immutable `lower_bound_limit` and `upper_bound_limit`. Only `TREND_UP` may
request this shift. `TREND_DOWN` cannot request a downward shift and instead
uses the reduce-only recovery posture.

The connected Grid Lab path does not expose an upward-shift magnitude.
`trend_up_allowed_actions` controls which order actions are permitted in an
uptrend; it does not by itself move the grid or bound a center change.

### `RegimeActionPolicyConfig`

| Field | Default | Meaning | Safety implication |
| --- | --- | --- | --- |
| `schema_version` | `regime-action-policy/v1` | Version tag for the action-policy block. | Keeps permissions explicit and versioned. |
| `range_normal_allowed_actions` | `("hold", "exposure_increasing_buy", "exposure_increasing_sell")` | Allowed actions in a normal range. | Permits symmetric range management. |
| `range_high_volatility_allowed_actions` | `("hold", "exposure_increasing_buy", "exposure_increasing_sell")` | Allowed actions in a high-volatility range. | Still permissive, but only within the configured gate checks. |
| `trend_up_allowed_actions` | `("hold", "exposure_increasing_buy", "reduce_only_sell")` | Allowed actions in an uptrend. | Allows buying and inventory reduction, but not arbitrary exposure growth in both directions. |
| `trend_down_allowed_actions` | `("hold", "reduce_only_sell")` | Allowed actions in a downtrend. | Fail closed: exposure-increasing buys are excluded. |
| `uncertain_allowed_actions` | `("hold",)` | Allowed actions when the classifier is uncertain. | Strong fail-closed default. |

### `RegimeAdaptationConfig`

| Field | Default | Meaning | Safety implication |
| --- | --- | --- | --- |
| `schema_version` | `regime-adaptation-config/v2` | Version tag for the full regime-adaptation block. | Makes the whole regime contract fingerprintable. |
| `range_policy` | `rolling` | Range construction policy. `atr` uses the classifier's shared ATR period. | Keeps regime-aware range selection explicit. |
| `range_lookback_bars` | `100` | Rolling-range lookback in 1-minute bars. | Makes the rolling horizon explicit instead of silently reusing a legacy lookback field. |
| `range_atr_multiplier` | `2.0` | ATR multiplier used when the range policy is ATR-based. The ATR period comes from `indicators.atr_period`. | Controls how wide the admissible range can be. |
| `spacing_atr_multiplier` | `1.0` | ATR multiplier used for rung spacing. | Low values may create thin spacing; the warning layer now surfaces that risk. |
| `indicators` | nested defaults | Indicator configuration block. | Drives classifier windows and warm-up. |
| `gates` | nested defaults | Transition gate block. | Enforces persistence, age, cooldown, and material-change checks. |
| `action_policy` | nested defaults | Action-permission block. | Fail-closed permission surface for each regime state. |

## Transition safety and inventory invariants

Source: ticket 15.

- No overlapping active epochs.
- Old-epoch exposure is revoked before replacement activation.
- `cancel_all()` is synchronous within the bar in the backtest engine.
- Late fills are reconciled before activation and attributed to the old epoch.
- `ctx.account` is the authoritative inventory source for base holdings,
  quote holdings, grid inventory, and obligations.
- The replacement epoch only activates after cancellation, reconciliation,
  and validation all succeed.

## Dataset selection/readiness behavior

Source: tickets 10 and 11.

- Grid Lab uses the same backend-owned verified production archive and dataset
  identity model as Experiments.
- Selection returns one of `ready`, `pending`, `blocked`, or `unavailable`.
- The returned dataset identity and range identity are backend-owned and
  deterministic.
- Pending or unavailable ranges fail closed for strict replay.
- Dataset identity mismatch and range identity mismatch are both rejected.
- Missing data is routed through the existing archive sync/job workflow; the
  browser does not invent availability or candle counts.

## Evidence field reference

Source: tickets 16, 17, and the post-18 addendum.

### `GridLabRunEvidence`

Top-level fields:

- `schema_version`
- `provenance`
- `submitted_configuration`
- `dataset`
- `engine`
- `epochs`
- `transition_evidence`
- `warnings`

### Provenance

`GridLabEvidenceProvenance` contains:

- `computed`
- `unverified_sections`
- `required_sections`

This is fail-closed metadata, not a “success badge”. `computed=true` means the
run reached the evidence-producing end of replay, even if the completed run
emitted zero regime transitions. `unverified_sections` only marks sections that
could not be fully evidenced because replay was incomplete.

### Configuration evidence

`GridLabRunConfigurationEvidence` contains:

- `submitted`
- `effective`
- `submitted_identity`
- `effective_identity`

### Dataset evidence

`GridLabRunDatasetEvidence` contains:

- `selection`
- `snapshot`

### Engine evidence

`GridLabRunEngineEvidence` contains:

- `symbol`
- `bars`
- `start`
- `end`
- `initial_cash`
- `final_equity`
- `fees_paid`
- `metrics`
- `benchmarks`
- `equity_curve`
- `price_curve`
- `indicator_snapshots`
- `rejections`
- `trades`
- `liquidated`

`metrics` and `benchmarks` are backend-owned outputs. `indicator_snapshots`
mirrors the causal regime snapshot sequence, and each snapshot includes:

- `schema_version`
- `classifier_version`
- `bar_index`
- `timestamp`
- `close`
- `fast_ema`
- `slow_ema`
- `ema_relationship`
- `ema_slope`
- `rsi`
- `adx`
- `atr`
- `atr_pct`
- `volatility_percentile`
- `warmup`
- `missing_values`
- `state`
- `reason`

### Gate evidence

`GridLabGateEvidence` contains:

- `name`
- `passed`
- `observed`
- `threshold`
- `reason`

The `material_change` gate is an OR gate: `minimum_center_shift_atr` or
`minimum_range_width_change_fraction` can pass on its own. Its observed payload
records four distinct values: `center_movement_atr`,
`width_change_fraction`, `minimum_center_shift_atr`, and
`minimum_range_width_change_fraction`.

### Epoch evidence

`GridLabEpochEvidence` records the guarded transition story:

- request-time candidate snapshot: `epoch_index`, `previous_epoch_index`,
  `bar_index`, `timestamp`, `reason`, `decision_outcome`, `confirmed_state`,
  `previous_confirmed_state`, `raw_state`, `raw_state_streak`,
  `persistence_bars_required`, `requested_action`, `regime_state`, `lower`,
  `upper`, `levels`, `previous_lower`, `previous_upper`, `current_lower`,
  `current_upper`, `current_center`, `proposed_lower`, `proposed_upper`,
  `proposed_center`, `cancelled_order_tags`, `reconciled_base_inventory`,
  `reconciled_quote_holdings`, `late_fill_order_ids`,
  `late_fill_client_tags`
- activation-time snapshots: `reconciled_base_inventory_at_activation`,
  `reconciled_quote_holdings_at_activation`,
  `late_fill_order_ids_during_cancellation`,
  `late_fill_client_tags_during_cancellation`,
  `had_late_fill_during_cancellation`, `candidate_signature`,
  `activation_bar_index`, `activation_timestamp`, `validation_passed`,
  `validation_reason`, `validation_details`, `transition_from_epoch_index`,
  `transition_record_index`, `activated_epoch_index`,
  `replacement_order_tags`, `active`, `status`, `failure_reason`
- gate trace: `gates`

The request-time fields describe the candidate epoch before the replacement is
active. The `_at_activation` fields capture the post-cancellation inventory
snapshot used for activation validation, and the `_during_cancellation` fields
record fills that arrived while the old epoch was being cancelled.

### Warning strings

The post-18 addendum adds visible advisory warnings to
`GridLabRunEvidence.warnings`:

- `tight_spacing_economic_risk:...`
- `thin_spacing_margin:...`

These are evidence-layer warnings only; they do not reject the engine run.

## Existing Experiments compatibility statement

Experiments routes, schemas, and components were not modified by this epic.
Ticket 12 and ticket 17 both report unchanged Experiments behavior, and the
regression references remained green, including `App.test.tsx` and
`migrated-backtest.spec.ts`.

## Experiment matrix and comparison methodology

Source: ticket 17.

The comparison workflow runs three historical replays on the same backend-owned
dataset and range:

- `fixed`
- `legacy_price_drift`
- `regime_aware`

It compares historical replay outcomes only. It does not prove live-trading
behavior, execution quality on a venue, or future profitability. The frontend
renders authoritative backend evidence and raw deltas only.

## Known limitations and follow-up work

- The tight-spacing check is advisory only. It now surfaces a visible warning,
  but it is not a hard rejection. It uses round-trip taker fees only, assumes
  both legs are taker fills, and does not model slippage, maker/taker mix,
  minimum cycle profit, or exchange precision/min-notional constraints. The
  current implementation also uses one rung-fraction formula for every spacing
  mode instead of branching on the spacing type.
- The material-change gate uses two independent thresholds with OR semantics
  (`minimum_center_shift_atr` or `minimum_range_width_change_fraction`). The
  current MVP keeps that policy global rather than state-specific.
- The disconnected canonical adaptation model under
  `gridlab/src/gridlab/canonical/` exists, but ticket 15 confirmed it remained
  unused and unwired by this epic.
- Ticket 16 reused private `_build_config` / `_build_strategy` helpers to keep
  the run boundary minimal; a public accessor could be introduced later if the
  pattern needs to be reused elsewhere.
- Ticket 17’s real-backend browser runs can be slow on larger ranges and may hit
  timeouts under machine contention. That was documented as a verification
  limitation, not a product defect.

## Rollout checklist

| Item | Status | Evidence |
| --- | --- | --- |
| New route behind explicit opt-in | Satisfied | Ticket 11 adds `adaptation_mode="regime_aware"` as an explicit opt-in mode while preserving `fixed` and `legacy_price_drift`; ticket 12 keeps the new Grid Lab route additive only. |
| Existing Experiments regression suite green | Satisfied | Ticket 11 reports the full backend suite green; tickets 12, 13, 14, 15, 16, 17, and 18 all re-run focused/full suites and report `App.test.tsx` and `migrated-backtest.spec.ts` still green. |
| Clean verified production replay completed | Satisfied | Ticket 16’s route-level evidence run and ticket 17’s real-backend comparison/analysis runs use the backend-owned archive-backed replay path and verify real evidence rather than fixtures. |
| Incomplete dataset readiness fails closed | Satisfied | Ticket 10 rejects strict replay on non-ready ranges and points to the existing archive sync job path; readiness states are `ready`, `pending`, `blocked`, and `unavailable`. |
| Transition evidence reviewed manually | Satisfied | Ticket 15 says the orchestrator manually traced engine sequencing and `cancel_all()` semantics; ticket 16 says the reviewer read `gridlab_runs.py`, schemas, and route wiring line-by-line; ticket 17 and 18 repeat manual review of the evidence shapes and test bodies. |
| Economic spacing warnings visible | Satisfied | The post-18 addendum adds `tight_spacing_economic_risk` and `thin_spacing_margin` to `GridLabRunEvidence.warnings`, and ticket 18 confirms the warning is rendered visibly. |
| No Paper/Testnet/live claims introduced | Satisfied | Every ticket from 10 through 18 keeps Grid Lab documented as research/backtest-only, and no ticket answer claims Paper, Testnet, or live authority. |
