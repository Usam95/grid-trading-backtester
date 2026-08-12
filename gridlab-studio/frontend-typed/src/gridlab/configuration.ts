import type {
  GridLabDatasetSelectionResponse,
  GridLabRunRequest,
  GridSpec,
  RegimeActionPolicySpec,
  RegimeGateSpec,
  RegimeIndicatorSpec,
  RegimeSpec,
  StudioConfiguration,
} from "../research/port";

export type AdaptationMode = "fixed" | "legacy_price_drift" | "regime_aware";
export type ActionOption = NonNullable<StudioConfiguration["action_options"]>[number];

// Canonical display label per mode. This is the single source of truth used
// when labelling the current run for comparison — the label and mode must
// always be derived from the submitted/effective adaptation mode, never
// hardcoded to "Regime aware".
export const ADAPTATION_MODE_LABELS: Record<AdaptationMode, string> = {
  fixed: "Fixed",
  legacy_price_drift: "Legacy price drift",
  regime_aware: "Regime aware",
};

export const CONFIGURATION_SUMMARY_LABELS: Record<string, string> = {
  adaptation_mode: "Adaptation mode",
  dataset_identity: "Dataset identity",
  range_identity: "Range identity",
  strict_replay: "Strict replay",
  initial_quote_allocation: "Initial quote allocation",
  base_holdings_bootstrap_allocation: "Base holdings bootstrap allocation",
  direction: "Direction",
  spacing: "Spacing",
  grid_levels: "Grid levels",
  sizing_mode: "Sizing mode",
  sizing_value: "Sizing value",
  maker_fee: "Maker fee",
  taker_fee: "Taker fee",
  fill_mode: "Fill mode",
  take_profit_fraction: "Take-profit fraction",
  stop_loss_fraction: "Stop-loss fraction",
  max_base_inventory: "Maximum base inventory",
  range_policy: "Range policy",
  active_range_parameter: "Active range parameter",
  ignored_range_parameter: "Ignored range parameter (not used by this policy)",
  spacing_atr_multiplier: "Spacing ATR multiplier",
  classifier_fingerprint: "Classifier fingerprint",
  action_policy_fingerprint: "Action policy fingerprint",
};

// Plain-language explanation of each mode's semantics, shown directly beside
// its radio option so the distinction between the three modes is explicit
// rather than left implicit in a label alone.
export const ADAPTATION_MODE_OPTIONS: Array<{ value: AdaptationMode; label: string; description: string }> = [
  { value: "fixed", label: "Fixed", description: "One grid plan for the entire replay; the ladder never moves." },
  { value: "legacy_price_drift", label: "Legacy price drift", description: "Moves the range using the legacy drift policy, without regime classification." },
  { value: "regime_aware", label: "Regime aware", description: "Uses past-only market classification and guarded transitions to adapt the range over time." },
];

export function sortActions(
  values: readonly string[],
  actionOptions: ActionOption[] = [],
): string[] {
  if (actionOptions.length === 0) return [...values];
  const order = actionOptions.map((option) => option.key);
  return [...values]
    .filter((value) => order.includes(value))
    .sort((a, b) => order.indexOf(a) - order.indexOf(b));
}

export type RegimeActionPolicyDraft = {
  range_normal_allowed_actions: string[];
  range_high_volatility_allowed_actions: string[];
  trend_up_allowed_actions: string[];
  trend_down_allowed_actions: string[];
  uncertain_allowed_actions: string[];
};

export type RegimeDraft = {
  range_policy: "rolling" | "atr";
  range_lookback_bars: number | undefined;
  range_atr_multiplier: number | undefined;
  spacing_atr_multiplier: number | undefined;
  indicators: {
    fast_ema_period: number | undefined;
    slow_ema_period: number | undefined;
    ema_slope_lookback: number | undefined;
    rsi_period: number | undefined;
    rsi_trend_up_threshold: number | undefined;
    rsi_trend_down_threshold: number | undefined;
    adx_period: number | undefined;
    adx_trend_enter_threshold: number | undefined;
    adx_trend_exit_threshold: number | undefined;
    atr_period: number | undefined;
    volatility_window: number | undefined;
    high_volatility_enter_percentile: number | undefined;
    high_volatility_exit_percentile: number | undefined;
    high_volatility_atr_pct_threshold: number | undefined | null;
  };
  gates: {
    persistence_bars: number | undefined;
    minimum_epoch_age_bars: number | undefined;
    cooldown_bars: number | undefined;
    minimum_center_shift_atr: number | undefined;
    minimum_range_width_change_fraction: number | undefined;
  };
  action_policy: RegimeActionPolicyDraft;
};

export type GridLabDraft = {
  adaptation_mode: AdaptationMode;
  regime: RegimeDraft;
};

export type GridLabSubmissionPayload = GridLabRunRequest;

export type ComparisonMode = AdaptationMode;

export function rangeKey(range: { start: string; end: string }): string {
  return `${range.start}|${range.end}`;
}

export function numberToBarsText(value: number | undefined): string {
  if (value === undefined || !Number.isFinite(value) || value <= 0) return "Enter a whole 1-minute bar count.";
  const hours = value / 60;
  const days = value / 1440;
  const duration = value >= 1440
    ? `${days.toFixed(days >= 10 ? 0 : 2)} days`
    : value >= 60
      ? `${hours.toFixed(hours >= 10 ? 0 : 2)} hours`
      : `${value.toFixed(0)} minutes`;
  return `${value.toFixed(0)} bars ≈ ${duration} at 1-minute resolution.`;
}

export function numberFieldError(value: number | undefined, label: string, min?: number, max?: number): string | undefined {
  if (value === undefined || Number.isNaN(value)) return `${label} is required.`;
  if (typeof min === "number" && value < min) return `${label} must be at least ${min}.`;
  if (typeof max === "number" && value > max) return `${label} must be at most ${max}.`;
  return undefined;
}

export function buildRegimeSpec(
  draft: GridLabDraft,
  actionOptions: ActionOption[] = [],
): RegimeSpec | undefined {
  if (draft.adaptation_mode !== "regime_aware") return undefined;
  const indicators: RegimeIndicatorSpec = {
    schema_version: "regime-indicators/v2",
    fast_ema_period: draft.regime.indicators.fast_ema_period,
    slow_ema_period: draft.regime.indicators.slow_ema_period,
    ema_slope_lookback: draft.regime.indicators.ema_slope_lookback,
    rsi_period: draft.regime.indicators.rsi_period,
    rsi_trend_up_threshold: draft.regime.indicators.rsi_trend_up_threshold,
    rsi_trend_down_threshold: draft.regime.indicators.rsi_trend_down_threshold,
    adx_period: draft.regime.indicators.adx_period,
    adx_trend_enter_threshold: draft.regime.indicators.adx_trend_enter_threshold,
    adx_trend_exit_threshold: draft.regime.indicators.adx_trend_exit_threshold,
    atr_period: draft.regime.indicators.atr_period,
    volatility_window: draft.regime.indicators.volatility_window,
    high_volatility_enter_percentile: draft.regime.indicators.high_volatility_enter_percentile,
    high_volatility_exit_percentile: draft.regime.indicators.high_volatility_exit_percentile,
    high_volatility_atr_pct_threshold: draft.regime.indicators.high_volatility_atr_pct_threshold,
  };
  const gates: RegimeGateSpec = {
    schema_version: "regime-gates/v3",
    persistence_bars: draft.regime.gates.persistence_bars,
    minimum_epoch_age_bars: draft.regime.gates.minimum_epoch_age_bars,
    cooldown_bars: draft.regime.gates.cooldown_bars,
    minimum_center_shift_atr: draft.regime.gates.minimum_center_shift_atr,
    minimum_range_width_change_fraction: draft.regime.gates.minimum_range_width_change_fraction,
  };
  const action_policy: RegimeActionPolicySpec = {
    schema_version: "regime-action-policy/v1",
    range_normal_allowed_actions: sortActions(draft.regime.action_policy.range_normal_allowed_actions, actionOptions),
    range_high_volatility_allowed_actions: sortActions(draft.regime.action_policy.range_high_volatility_allowed_actions, actionOptions),
    trend_up_allowed_actions: sortActions(draft.regime.action_policy.trend_up_allowed_actions, actionOptions),
    trend_down_allowed_actions: sortActions(draft.regime.action_policy.trend_down_allowed_actions, actionOptions),
    uncertain_allowed_actions: sortActions(draft.regime.action_policy.uncertain_allowed_actions, actionOptions),
  };
  return {
    schema_version: "regime-adaptation-config/v2",
    range_policy: draft.regime.range_policy,
    range_lookback_bars: draft.regime.range_lookback_bars,
    range_atr_multiplier: draft.regime.range_atr_multiplier,
    spacing_atr_multiplier: draft.regime.spacing_atr_multiplier,
    indicators,
    gates,
    action_policy,
  };
}

export function buildGridLabDraft(configuration: StudioConfiguration): GridLabDraft {
  const defaults = configuration.regime_defaults;
  return {
    adaptation_mode: "fixed",
    regime: {
      range_policy: defaults.range_policy,
      range_lookback_bars: defaults.range_lookback_bars,
      range_atr_multiplier: defaults.range_atr_multiplier,
      spacing_atr_multiplier: defaults.spacing_atr_multiplier,
      indicators: {
        fast_ema_period: defaults.indicators.fast_ema_period,
        slow_ema_period: defaults.indicators.slow_ema_period,
        ema_slope_lookback: defaults.indicators.ema_slope_lookback,
        rsi_period: defaults.indicators.rsi_period,
        rsi_trend_up_threshold: defaults.indicators.rsi_trend_up_threshold,
        rsi_trend_down_threshold: defaults.indicators.rsi_trend_down_threshold,
        adx_period: defaults.indicators.adx_period,
        adx_trend_enter_threshold: defaults.indicators.adx_trend_enter_threshold,
        adx_trend_exit_threshold: defaults.indicators.adx_trend_exit_threshold,
        atr_period: defaults.indicators.atr_period,
        volatility_window: defaults.indicators.volatility_window,
        high_volatility_enter_percentile: defaults.indicators.high_volatility_enter_percentile,
        high_volatility_exit_percentile: defaults.indicators.high_volatility_exit_percentile,
        high_volatility_atr_pct_threshold: defaults.indicators.high_volatility_atr_pct_threshold,
      },
      gates: {
        persistence_bars: defaults.gates.persistence_bars,
        minimum_epoch_age_bars: defaults.gates.minimum_epoch_age_bars,
        cooldown_bars: defaults.gates.cooldown_bars,
        minimum_center_shift_atr: defaults.gates.minimum_center_shift_atr,
        minimum_range_width_change_fraction: defaults.gates.minimum_range_width_change_fraction,
      },
      action_policy: {
        range_normal_allowed_actions: sortActions(defaults.action_policy.range_normal_allowed_actions ?? [], configuration.action_options ?? []),
        range_high_volatility_allowed_actions: sortActions(defaults.action_policy.range_high_volatility_allowed_actions ?? [], configuration.action_options ?? []),
        trend_up_allowed_actions: sortActions(defaults.action_policy.trend_up_allowed_actions ?? [], configuration.action_options ?? []),
        trend_down_allowed_actions: sortActions(defaults.action_policy.trend_down_allowed_actions ?? [], configuration.action_options ?? []),
        uncertain_allowed_actions: sortActions(defaults.action_policy.uncertain_allowed_actions ?? [], configuration.action_options ?? []),
      },
    },
  };
}

export function validateDraft(draft: GridLabDraft): Record<string, string> {
  const errors: Record<string, string> = {};
  if (draft.adaptation_mode === "regime_aware") {
    if (!draft.regime.range_policy) {
      errors.range_policy = "Range policy is required.";
    }
    if (draft.regime.range_lookback_bars === undefined) {
      errors.range_lookback_bars = "Range lookback bars is required.";
    } else if (!Number.isInteger(draft.regime.range_lookback_bars)) {
      errors.range_lookback_bars = "Range lookback bars must be a whole number.";
    } else if (draft.regime.range_lookback_bars < 1) {
      errors.range_lookback_bars = "Range lookback bars must be at least 1.";
    }
    if (draft.regime.range_atr_multiplier === undefined) {
      errors.range_atr_multiplier = "Range ATR multiplier is required.";
    } else if (draft.regime.range_atr_multiplier <= 0) {
      errors.range_atr_multiplier = "Range ATR multiplier must be greater than 0.";
    }
    if (draft.regime.spacing_atr_multiplier === undefined) {
      errors.spacing_atr_multiplier = "Spacing ATR multiplier is required.";
    } else if (draft.regime.spacing_atr_multiplier <= 0) {
      errors.spacing_atr_multiplier = "Spacing ATR multiplier must be greater than 0.";
    }
    const indicators = draft.regime.indicators;
    if (indicators.fast_ema_period === undefined) errors.fast_ema_period = "fast ema period is required.";
    else if (indicators.fast_ema_period < 2) errors.fast_ema_period = "Fast EMA period must be at least 2.";
    if (indicators.slow_ema_period === undefined) errors.slow_ema_period = "slow ema period is required.";
    else if (indicators.slow_ema_period < 2) errors.slow_ema_period = "Slow EMA period must be at least 2.";
    if (indicators.fast_ema_period !== undefined && indicators.slow_ema_period !== undefined && indicators.fast_ema_period >= indicators.slow_ema_period) {
      errors.fast_ema_period = "Fast EMA period must be less than the slow EMA period.";
    }
    if (indicators.ema_slope_lookback === undefined) errors.ema_slope_lookback = "ema slope lookback is required.";
    else if (indicators.ema_slope_lookback < 1) errors.ema_slope_lookback = "EMA slope lookback must be at least 1.";
    if (indicators.ema_slope_lookback !== undefined && indicators.fast_ema_period !== undefined && indicators.ema_slope_lookback >= indicators.fast_ema_period) {
      errors.ema_slope_lookback = "EMA slope lookback must be less than the fast EMA period.";
    }
    if (indicators.rsi_period === undefined) errors.rsi_period = "rsi period is required.";
    else if (indicators.rsi_period < 2) errors.rsi_period = "RSI period must be at least 2.";
    if (indicators.rsi_trend_up_threshold === undefined) errors.rsi_trend_up_threshold = "rsi trend up threshold is required.";
    else if (indicators.rsi_trend_up_threshold < 0 || indicators.rsi_trend_up_threshold > 100) errors.rsi_trend_up_threshold = "RSI trend up threshold must be between 0 and 100.";
    if (indicators.rsi_trend_down_threshold === undefined) errors.rsi_trend_down_threshold = "rsi trend down threshold is required.";
    else if (indicators.rsi_trend_down_threshold < 0 || indicators.rsi_trend_down_threshold > 100) errors.rsi_trend_down_threshold = "RSI trend down threshold must be between 0 and 100.";
    if (indicators.rsi_trend_down_threshold !== undefined && indicators.rsi_trend_up_threshold !== undefined && indicators.rsi_trend_down_threshold >= indicators.rsi_trend_up_threshold) {
      errors.rsi_trend_down_threshold = "RSI down threshold must be less than the RSI up threshold.";
    }
    if (indicators.adx_period === undefined) errors.adx_period = "adx period is required.";
    else if (indicators.adx_period < 2) errors.adx_period = "ADX period must be at least 2.";
    if (indicators.adx_trend_enter_threshold === undefined) errors.adx_trend_enter_threshold = "adx trend enter threshold is required.";
    else if (indicators.adx_trend_enter_threshold < 0) errors.adx_trend_enter_threshold = "ADX trend enter threshold must be at least 0.";
    if (indicators.adx_trend_exit_threshold === undefined) errors.adx_trend_exit_threshold = "adx trend exit threshold is required.";
    else if (indicators.adx_trend_exit_threshold < 0) errors.adx_trend_exit_threshold = "ADX trend exit threshold must be at least 0.";
    if (indicators.adx_trend_exit_threshold !== undefined && indicators.adx_trend_enter_threshold !== undefined && indicators.adx_trend_exit_threshold >= indicators.adx_trend_enter_threshold) {
      errors.adx_trend_exit_threshold = "ADX exit threshold must be less than the ADX enter threshold.";
    }
    if (indicators.atr_period === undefined) errors.atr_period = "atr period is required.";
    else if (indicators.atr_period < 2) errors.atr_period = "ATR period must be at least 2.";
    if (indicators.volatility_window === undefined) errors.volatility_window = "volatility window is required.";
    else if (indicators.volatility_window < 2) errors.volatility_window = "Volatility window must be at least 2.";
    if (indicators.high_volatility_enter_percentile === undefined) errors.high_volatility_enter_percentile = "high volatility enter percentile is required.";
    else if (indicators.high_volatility_enter_percentile < 0 || indicators.high_volatility_enter_percentile > 1) errors.high_volatility_enter_percentile = "High-volatility enter percentile must be between 0 and 1.";
    if (indicators.high_volatility_exit_percentile === undefined) errors.high_volatility_exit_percentile = "high volatility exit percentile is required.";
    else if (indicators.high_volatility_exit_percentile < 0 || indicators.high_volatility_exit_percentile > 1) errors.high_volatility_exit_percentile = "High-volatility exit percentile must be between 0 and 1.";
    if (indicators.high_volatility_exit_percentile !== undefined && indicators.high_volatility_enter_percentile !== undefined && indicators.high_volatility_exit_percentile >= indicators.high_volatility_enter_percentile) {
      errors.high_volatility_exit_percentile = "High-volatility exit percentile must be less than the enter percentile.";
    }
    if (indicators.high_volatility_atr_pct_threshold !== undefined && indicators.high_volatility_atr_pct_threshold !== null && indicators.high_volatility_atr_pct_threshold < 0) {
      errors.high_volatility_atr_pct_threshold = "High-volatility ATR pct threshold must be at least 0.";
    }
    if (draft.regime.gates.persistence_bars === undefined) errors.persistence_bars = "persistence bars is required.";
    else if (draft.regime.gates.persistence_bars < 1) errors.persistence_bars = "Persistence bars must be at least 1.";
    if (draft.regime.gates.minimum_epoch_age_bars === undefined) errors.minimum_epoch_age_bars = "minimum epoch age bars is required.";
    else if (draft.regime.gates.minimum_epoch_age_bars < 0) errors.minimum_epoch_age_bars = "Minimum epoch age bars must be at least 0.";
    if (draft.regime.gates.cooldown_bars === undefined) errors.cooldown_bars = "cooldown bars is required.";
    else if (draft.regime.gates.cooldown_bars < 0) errors.cooldown_bars = "Cooldown bars must be at least 0.";
    if (draft.regime.gates.minimum_center_shift_atr === undefined) errors.minimum_center_shift_atr = "minimum center shift atr is required.";
    else if (draft.regime.gates.minimum_center_shift_atr <= 0) errors.minimum_center_shift_atr = "Minimum center shift must be greater than 0.";
    if (draft.regime.gates.minimum_range_width_change_fraction === undefined) errors.minimum_range_width_change_fraction = "minimum range width change fraction is required.";
    else if (draft.regime.gates.minimum_range_width_change_fraction <= 0) errors.minimum_range_width_change_fraction = "Minimum range width change fraction must be greater than 0.";
    for (const [key, value] of Object.entries(draft.regime.action_policy)) {
      if (value.length === 0) {
        errors[key] = `${key.replaceAll("_", " ")} is required.`;
      }
    }
  }
  return errors;
}

export function buildGridLabSubmissionPayload({
  selection,
  draft,
  strictReplay,
  actionOptions = [],
}: {
  selection: GridLabDatasetSelectionResponse;
  draft: GridLabDraft;
  strictReplay: boolean;
  actionOptions?: ActionOption[];
}): GridLabSubmissionPayload {
  const grid: GridSpec = {
    adaptation_mode: draft.adaptation_mode,
    regime: buildRegimeSpec(draft, actionOptions),
  };
  return {
    dataset_identity: selection.dataset_identity,
    range_identity: selection.range_identity,
    strict_replay: strictReplay,
    spec: { grid },
  };
}

export function buildGridLabComparisonPayload({
  anchor,
  mode,
}: {
  anchor: GridLabRunRequest;
  mode: ComparisonMode;
}): GridLabSubmissionPayload {
  const anchorGrid = { ...(anchor.spec?.grid ?? {}) };
  delete (anchorGrid as Record<string, unknown>).regime;
  return {
    dataset_identity: anchor.dataset_identity,
    range_identity: anchor.range_identity,
    strict_replay: anchor.strict_replay,
    spec: {
      ...(anchor.spec ?? {}),
      grid: {
        ...anchorGrid,
        adaptation_mode: mode,
      },
    },
  };
}