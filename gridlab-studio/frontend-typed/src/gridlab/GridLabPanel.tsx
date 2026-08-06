import { useEffect, useMemo, useState } from "react";

import { GridLabAnalysis } from "./GridLabAnalysis";
import { GridLabComparison } from "./GridLabComparison";
import type {
  FrozenProductionPanel,
  GridLabDatasetSelectionRequest,
  GridLabDatasetSelectionResponse,
  GridLabRunEvidence,
  GridLabRunRequest,
  GridLabRunJob,
  GridSpec,
  RegimeActionPolicySpec,
  RegimeGateSpec,
  RegimeIndicatorSpec,
  RegimeSpec,
  ResearchPort,
  StudioConfiguration,
} from "../research/port";

type AdaptationMode = "fixed" | "legacy_price_drift" | "regime_aware";

type RegimeActionPolicyDraft = {
  range_normal_allowed_actions: string;
  range_high_volatility_allowed_actions: string;
  trend_up_allowed_actions: string;
  trend_down_allowed_actions: string;
  uncertain_allowed_actions: string;
};

type RegimeDraft = {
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

type GridLabDraft = {
  adaptation_mode: AdaptationMode;
  regime: RegimeDraft;
};

export type GridLabSubmissionPayload = GridLabRunRequest;

type ComparisonMode = "fixed" | "legacy_price_drift";

function rangeKey(range: { start: string; end: string }): string {
  return `${range.start}|${range.end}`;
}

function parseActions(value: string): string[] {
  return value
    .split(/[\n,]/g)
    .map((item) => item.trim())
    .filter(Boolean);
}

function actionsToText(value: string[] | undefined): string {
  return value?.join(", ") ?? "";
}

function numberToBarsText(value: number | undefined): string {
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

function numberFieldError(value: number | undefined, label: string, min?: number, max?: number): string | undefined {
  if (value === undefined || Number.isNaN(value)) return `${label} is required.`;
  if (typeof min === "number" && value < min) return `${label} must be at least ${min}.`;
  if (typeof max === "number" && value > max) return `${label} must be at most ${max}.`;
  return undefined;
}

function NumberField({
  label,
  value,
  onChange,
  min,
  max,
  step,
  hint,
  error,
}: {
  label: string;
  value: number | undefined;
  onChange(value: number | undefined): void;
  min?: number;
  max?: number;
  step?: number;
  hint?: string;
  error?: string;
}) {
  const fieldId = label.replace(/\s+/g, "-").toLowerCase();
  const [text, setText] = useState(value === undefined ? "" : String(value));

  useEffect(() => {
    setText(value === undefined ? "" : String(value));
  }, [value]);

  const computedError = error ?? numberFieldError(value, label, min, max);

  return (
    <label htmlFor={fieldId} className={computedError ? "field-invalid" : undefined}>
      {label}
      <input
        id={fieldId}
        type="number"
        step={step}
        inputMode="decimal"
        value={text}
        aria-invalid={computedError ? true : undefined}
        onChange={(event) => {
          const raw = event.currentTarget.value;
          setText(raw);
          if (raw.trim() === "") {
            onChange(undefined);
            return;
          }
          const parsed = Number(raw.replace(",", "."));
          onChange(Number.isFinite(parsed) ? parsed : undefined);
        }}
      />
      {hint && <small className="field-hint">{hint}</small>}
      {computedError && <small className="field-error" role="alert">{computedError}</small>}
    </label>
  );
}

function TextAreaField({
  label,
  value,
  onChange,
  hint,
  error,
}: {
  label: string;
  value: string;
  onChange(value: string): void;
  hint?: string;
  error?: string;
}) {
  const fieldId = label.replace(/\s+/g, "-").toLowerCase();
  return (
    <label htmlFor={fieldId} className={error ? "field-invalid" : undefined}>
      {label}
      <textarea
        id={fieldId}
        rows={2}
        value={value}
        onChange={(event) => onChange(event.currentTarget.value)}
      />
      {hint && <small className="field-hint">{hint}</small>}
      {error && <small className="field-error" role="alert">{error}</small>}
    </label>
  );
}

function buildRegimeSpec(draft: GridLabDraft): RegimeSpec | undefined {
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
    range_normal_allowed_actions: parseActions(draft.regime.action_policy.range_normal_allowed_actions),
    range_high_volatility_allowed_actions: parseActions(draft.regime.action_policy.range_high_volatility_allowed_actions),
    trend_up_allowed_actions: parseActions(draft.regime.action_policy.trend_up_allowed_actions),
    trend_down_allowed_actions: parseActions(draft.regime.action_policy.trend_down_allowed_actions),
    uncertain_allowed_actions: parseActions(draft.regime.action_policy.uncertain_allowed_actions),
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

function buildGridLabDraft(configuration: StudioConfiguration): GridLabDraft {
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
        range_normal_allowed_actions: actionsToText(defaults.action_policy.range_normal_allowed_actions),
        range_high_volatility_allowed_actions: actionsToText(defaults.action_policy.range_high_volatility_allowed_actions),
        trend_up_allowed_actions: actionsToText(defaults.action_policy.trend_up_allowed_actions),
        trend_down_allowed_actions: actionsToText(defaults.action_policy.trend_down_allowed_actions),
        uncertain_allowed_actions: actionsToText(defaults.action_policy.uncertain_allowed_actions),
      },
    },
  };
}

function validateDraft(draft: GridLabDraft): Record<string, string> {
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
      if (parseActions(value).length === 0) {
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
}: {
  selection: GridLabDatasetSelectionResponse;
  draft: GridLabDraft;
  strictReplay: boolean;
}): GridLabSubmissionPayload {
  const grid: GridSpec = {
    adaptation_mode: draft.adaptation_mode,
    regime: buildRegimeSpec(draft),
  };
  return {
    dataset_identity: selection.dataset_identity,
    range_identity: selection.range_identity,
    strict_replay: strictReplay,
    spec: { grid },
  };
}

function buildGridLabComparisonPayload({
  selection,
  strictReplay,
  mode,
}: {
  selection: GridLabDatasetSelectionResponse;
  strictReplay: boolean;
  mode: ComparisonMode;
}): GridLabSubmissionPayload {
  return {
    dataset_identity: selection.dataset_identity,
    range_identity: selection.range_identity,
    strict_replay: strictReplay,
    spec: {
      grid: {
        adaptation_mode: mode,
      },
    },
  };
}

export function GridLabPanel({ research }: { research: ResearchPort }) {
  const [configuration, setConfiguration] = useState<StudioConfiguration>();
  const [archive, setArchive] = useState<FrozenProductionPanel>();
  const [selection, setSelection] = useState<GridLabDatasetSelectionResponse>();
  const [draft, setDraft] = useState<GridLabDraft>();
  const [selectedDatasetId, setSelectedDatasetId] = useState("");
  const [selectedRangeKey, setSelectedRangeKey] = useState("");
  const [strictReplay, setStrictReplay] = useState(true);
  const [selectionError, setSelectionError] = useState<string>();
  const [payload, setPayload] = useState<GridLabSubmissionPayload>();
  const [runJob, setRunJob] = useState<GridLabRunJob>();
  const [comparisonJobs, setComparisonJobs] = useState<Array<{ mode: ComparisonMode; label: string; job: GridLabRunJob }>>([]);
  const [comparisonError, setComparisonError] = useState<string>();
  const [comparisonRunning, setComparisonRunning] = useState(false);
  const [submitError, setSubmitError] = useState<string>();

  useEffect(() => {
    let active = true;
    void research.getConfiguration()
      .then((value) => {
        if (!active) return;
        setConfiguration(value);
        setDraft(buildGridLabDraft(value));
      })
      .catch((reason) => {
        if (active) setSelectionError(reason instanceof Error ? reason.message : "Configuration unavailable");
      });
    return () => {
      active = false;
    };
  }, [research]);

  useEffect(() => {
    let active = true;
    void research.getProductionArchive()
      .then((value) => {
        if (!active) return;
        setArchive(value);
        const firstDataset = value.datasets[0];
        const firstRange = firstDataset?.verified_ranges[0];
        if (firstDataset) setSelectedDatasetId((current) => current || firstDataset.dataset_id);
        if (firstRange) setSelectedRangeKey((current) => current || rangeKey(firstRange));
      })
      .catch((reason) => {
        if (active) setSelectionError(reason instanceof Error ? reason.message : "Archive unavailable");
      });
    return () => {
      active = false;
    };
  }, [research]);

  const selectedDataset = useMemo(
    () => archive?.datasets.find((dataset) => dataset.dataset_id === selectedDatasetId),
    [archive, selectedDatasetId],
  );
  const selectedRange = useMemo(
    () => selectedDataset?.verified_ranges.find((range) => rangeKey(range) === selectedRangeKey)
      ?? selectedDataset?.verified_ranges[0],
    [selectedDataset, selectedRangeKey],
  );

  useEffect(() => {
    if (!selectedDataset || !selectedDataset.verified_ranges.length) return;
    const available = selectedDataset.verified_ranges.find((range) => rangeKey(range) === selectedRangeKey)
      ?? selectedDataset.verified_ranges[0];
    if (available && rangeKey(available) !== selectedRangeKey) {
      setSelectedRangeKey(rangeKey(available));
    }
  }, [selectedDataset, selectedRangeKey]);

  useEffect(() => {
    if (!research.selectGridLabDataset || !selectedDataset || !selectedRange) return;
    const request: GridLabDatasetSelectionRequest = {
      symbol: selectedDataset.symbol,
      start: selectedRange.start,
      end: selectedRange.end,
      strict_replay: strictReplay,
    };
    let active = true;
    setSelectionError(undefined);
    void research.selectGridLabDataset(request)
      .then((value) => {
        if (!active) return;
        setSelection(value);
      })
      .catch((reason) => {
        if (active) setSelectionError(reason instanceof Error ? reason.message : "Dataset selection unavailable");
      });
    return () => {
      active = false;
    };
  }, [research, selectedDataset, selectedRange, strictReplay]);

  const validationErrors = useMemo(() => (draft ? validateDraft(draft) : {}), [draft]);
  const selectionReady = selection?.readiness === "ready" || (!strictReplay && selection?.readiness === "pending");
  const canPreview = !!selection && !!draft && selectionReady && Object.keys(validationErrors).length === 0;
  const barsHint = draft ? numberToBarsText(draft.regime.indicators.slow_ema_period) : "";

  function updateDraft<K extends keyof GridLabDraft>(key: K, value: GridLabDraft[K]) {
    setDraft((current) => current ? { ...current, [key]: value } : current);
  }

  function updateRegime<K extends keyof RegimeDraft>(key: K, value: RegimeDraft[K]) {
    setDraft((current) => current ? { ...current, regime: { ...current.regime, [key]: value } } : current);
  }

  function updateIndicator<K extends keyof RegimeDraft["indicators"]>(key: K, value: RegimeDraft["indicators"][K]) {
    setDraft((current) => current ? { ...current, regime: { ...current.regime, indicators: { ...current.regime.indicators, [key]: value } } } : current);
  }

  function updateGate<K extends keyof RegimeDraft["gates"]>(key: K, value: RegimeDraft["gates"][K]) {
    setDraft((current) => current ? { ...current, regime: { ...current.regime, gates: { ...current.regime.gates, [key]: value } } } : current);
  }

  function updatePolicy<K extends keyof RegimeActionPolicyDraft>(key: K, value: RegimeActionPolicyDraft[K]) {
    setDraft((current) => current ? { ...current, regime: { ...current.regime, action_policy: { ...current.regime.action_policy, [key]: value } } } : current);
  }

  function previewPayload() {
    if (!selection || !draft) return;
    const next = buildGridLabSubmissionPayload({ selection, draft, strictReplay });
    setPayload(next);
    setSubmitError(undefined);
    console.info("Grid Lab submission payload preview", next);
  }

  const regimeErrors = draft ? validateDraft(draft) : {};
  const canRun = canPreview && selection?.readiness === "ready";

  useEffect(() => {
    if (!runJob || !research.getGridLabRunJob) return;
    let active = true;
    const poll = async () => {
      try {
        const next = await research.getGridLabRunJob!(runJob.id);
        if (!active) return;
        setRunJob(next);
        if (["COMPLETED", "FAILED", "CANCELLED"].includes(next.status)) {
          return;
        }
        window.setTimeout(() => {
          void poll();
        }, 1000);
      } catch (error) {
        if (active) {
          setSubmitError(error instanceof Error ? error.message : "Grid Lab run unavailable");
        }
      }
    };
    void poll();
    return () => {
      active = false;
    };
  }, [research, runJob?.id]);

  useEffect(() => {
    if (!research.getGridLabRunJob) return;
    const activeJobs = comparisonJobs.filter(({ job }) => !["COMPLETED", "FAILED", "CANCELLED"].includes(job.status));
    if (activeJobs.length === 0) {
      setComparisonRunning(false);
      return;
    }
    let active = true;
    const timeout = window.setTimeout(async () => {
      try {
        const next = await Promise.all(comparisonJobs.map(async (entry) => {
          if (["COMPLETED", "FAILED", "CANCELLED"].includes(entry.job.status)) return entry;
          return { ...entry, job: await research.getGridLabRunJob!(entry.job.id) };
        }));
        if (!active) return;
        setComparisonJobs(next);
        if (next.some(({ job }) => !["COMPLETED", "FAILED", "CANCELLED"].includes(job.status))) {
          setComparisonRunning(true);
        } else {
          setComparisonRunning(false);
        }
      } catch (reason) {
        if (active) {
          setComparisonError(reason instanceof Error ? reason.message : "Grid Lab comparison unavailable");
          setComparisonRunning(false);
        }
      }
    }, 1000);
    return () => {
      active = false;
      window.clearTimeout(timeout);
    };
  }, [comparisonJobs, research]);

  function runBacktest() {
    if (!canRun || !selection || !draft || !research.createGridLabRunJob) return;
    const next = buildGridLabSubmissionPayload({ selection, draft, strictReplay });
    setPayload(next);
    setSubmitError(undefined);
    void research.createGridLabRunJob(next)
      .then((job) => setRunJob(job))
      .catch((reason) => {
        setSubmitError(reason instanceof Error ? reason.message : "Grid Lab run unavailable");
      });
  }

  async function runBaselines() {
    const createGridLabRunJob = research.createGridLabRunJob;
    if (!selection || !draft || !createGridLabRunJob) return;
    setComparisonError(undefined);
    setComparisonRunning(true);
    try {
      const requests: Array<{ mode: ComparisonMode; label: string; request: GridLabSubmissionPayload }> = [
        { mode: "fixed", label: "Fixed", request: buildGridLabComparisonPayload({ selection, strictReplay, mode: "fixed" }) },
        { mode: "legacy_price_drift", label: "Legacy price drift", request: buildGridLabComparisonPayload({ selection, strictReplay, mode: "legacy_price_drift" }) },
      ];
      const jobs = await Promise.all(requests.map(async ({ request }) => createGridLabRunJob(request)));
      setComparisonJobs(requests.map((entry, index) => ({ mode: entry.mode, label: entry.label, job: jobs[index]! })));
      setComparisonRunning(jobs.some((job) => !["COMPLETED", "FAILED", "CANCELLED"].includes(job.status)));
    } catch (reason) {
      setComparisonError(reason instanceof Error ? reason.message : "Grid Lab comparison unavailable");
      setComparisonRunning(false);
    }
  }

  const comparisonRuns = useMemo(() => {
    const current: GridLabRunEvidence | undefined = runJob?.result ?? undefined;
    return [
      { label: "Regime aware", mode: "regime_aware" as const, evidence: current },
      ...comparisonJobs.map((entry) => ({ label: entry.label, mode: entry.mode, job: entry.job, evidence: entry.job.result ?? undefined })),
    ];
  }, [comparisonJobs, runJob?.result]);

  return (
    <section className="focus-card grid-lab-panel" aria-labelledby="grid-lab-heading">
      <div className="result-heading">
        <div>
          <p className="eyebrow">Research · Grid Lab</p>
          <h1 id="grid-lab-heading">Grid Lab</h1>
          <p className="section-copy">
            Backend-owned dataset selection, regime-aware configuration, and historical replay analysis. The browser previews the payload and submits real backend run jobs; it does not calculate results locally.
          </p>
        </div>
        <span className="scope">BACKEND EXECUTION · NO LIVE AUTHORITY</span>
      </div>

      {selectionError && <p className="error" role="alert">{selectionError}</p>}
      {submitError && <p className="error" role="alert">{submitError}</p>}

      <div className="workflow-guide">
        <strong>How this view works</strong>
        <span>1. Select a symbol and verified range. 2. Choose the adaptation mode. 3. Preview the payload. 4. Run the backend job and inspect the evidence.</span>
      </div>

      <fieldset>
        <legend>Dataset selection</legend>
        <label htmlFor="grid-lab-symbol">
          Symbol
          <select
            id="grid-lab-symbol"
            value={selectedDatasetId}
            onChange={(event) => {
              setSelectedDatasetId(event.currentTarget.value);
              const next = archive?.datasets.find((dataset) => dataset.dataset_id === event.currentTarget.value);
              setSelectedRangeKey(next?.verified_ranges[0] ? rangeKey(next.verified_ranges[0]) : "");
            }}
            disabled={!archive?.datasets.length}
          >
            {(archive?.datasets ?? []).map((dataset) => (
              <option key={dataset.dataset_id} value={dataset.dataset_id}>
                {dataset.symbol}
              </option>
            ))}
          </select>
        </label>

        <label htmlFor="grid-lab-range">
          Verified range
          <select
            id="grid-lab-range"
            value={selectedRangeKey}
            onChange={(event) => setSelectedRangeKey(event.currentTarget.value)}
            disabled={!selectedDataset?.verified_ranges.length}
          >
            {(selectedDataset?.verified_ranges ?? []).map((range) => (
              <option key={rangeKey(range)} value={rangeKey(range)}>
                {range.start} → {range.end}
              </option>
            ))}
          </select>
        </label>

        <label className="bound-symmetric">
          <input
            type="checkbox"
            checked={strictReplay}
            onChange={(event) => setStrictReplay(event.currentTarget.checked)}
          />
          Require strict replay readiness
        </label>

        {selection && (
          <div className="summary-grid">
            <article><span>Readiness</span><strong>{selection.readiness}</strong></article>
            <article><span>Admitted bytes</span><strong>{selection.actual_admitted_bytes.toLocaleString("en-US")}</strong></article>
            <article><span>Pending download</span><strong>{selection.estimated_pending_download_bytes.toLocaleString("en-US")}</strong></article>
            <article><span>Pending storage</span><strong>{selection.estimated_pending_storage_bytes.toLocaleString("en-US")}</strong></article>
          </div>
        )}

        {selection?.blocking_reasons?.length ? (
          <div className="validation-warning" role="alert">
            <strong>Backend selection warnings</strong>
            <ul>
              {selection.blocking_reasons.map((reason) => <li key={reason}>{reason}</li>)}
            </ul>
          </div>
        ) : null}

        {selection?.browser.blocking_reasons?.length ? (
          <div className="validation-warning" role="alert">
            <strong>Browser archive warnings</strong>
            <ul>
              {selection.browser.blocking_reasons.map((reason) => <li key={reason}>{reason}</li>)}
            </ul>
          </div>
        ) : null}

        <details className="workflow-guide">
          <summary>Archive sync guidance</summary>
          <div className="production-provenance">
            <div><strong>List jobs</strong><span>{selection?.archive_sync.list_jobs_path ?? "—"}</span></div>
            <div><strong>Create job</strong><span>{selection?.archive_sync.create_job_path ?? "—"}</span></div>
            <div><strong>Create symbol job</strong><span>{selection?.archive_sync.create_symbol_job_path ?? "—"}</span></div>
          </div>
        </details>
      </fieldset>

      <fieldset>
        <legend>Adaptation mode</legend>
        <div className="grid-mode-toggle" role="radiogroup" aria-label="Adaptation mode">
          {[
            ["fixed", "Fixed"],
            ["legacy_price_drift", "Legacy price drift"],
            ["regime_aware", "Regime aware"],
          ].map(([value, label]) => (
            <button
              type="button"
              key={value}
              role="radio"
              aria-checked={draft?.adaptation_mode === value}
              className={draft?.adaptation_mode === value ? "mode-toggle-option selected" : "mode-toggle-option"}
              onClick={() => setDraft((current) => current ? { ...current, adaptation_mode: value as AdaptationMode } : current)}
            >
              <span className="mode-toggle-badge">{label}</span>
            </button>
          ))}
        </div>
      </fieldset>

      {draft?.adaptation_mode === "regime_aware" && (
        <>
          <fieldset>
            <legend>Regime range and spacing</legend>
            <p className="note">At 1-minute resolution, 60 bars ≈ 1 hour and 1,440 bars ≈ 1 day.</p>
            <label htmlFor="range-policy">
              Range policy
              <select
                id="range-policy"
                value={draft.regime.range_policy}
                onChange={(event) => updateRegime("range_policy", event.currentTarget.value as RegimeDraft["range_policy"])}
              >
                <option value="rolling">Rolling</option>
                <option value="atr">ATR</option>
              </select>
            </label>
            <NumberField
              label="Range lookback (bars)"
              value={draft.regime.range_lookback_bars}
              onChange={(value) => updateRegime("range_lookback_bars", value)}
              min={1}
              step={1}
              hint="Rolling ranges use this many past 1-minute bars; 1,440 bars ≈ 1 day."
              error={regimeErrors.range_lookback_bars}
            />
            <NumberField
              label="Range ATR multiplier"
              value={draft.regime.range_atr_multiplier}
              onChange={(value) => updateRegime("range_atr_multiplier", value)}
              min={0.0001}
              hint="Half-width of the regime range in ATR units."
              error={regimeErrors.range_atr_multiplier}
            />
            <NumberField
              label="Spacing ATR multiplier"
              value={draft.regime.spacing_atr_multiplier}
              onChange={(value) => updateRegime("spacing_atr_multiplier", value)}
              min={0.0001}
              hint="Controls how widely the ladder is spaced in ATR units."
              error={regimeErrors.spacing_atr_multiplier}
            />
          </fieldset>

          <fieldset>
            <legend>Indicator evidence</legend>
            <NumberField label="Fast EMA period" value={draft.regime.indicators.fast_ema_period} onChange={(value) => updateIndicator("fast_ema_period", value)} min={2} hint="Fast trend EMA used with the slow EMA to detect direction." error={regimeErrors.fast_ema_period} />
            <NumberField label="Slow EMA period" value={draft.regime.indicators.slow_ema_period} onChange={(value) => updateIndicator("slow_ema_period", value)} min={2} hint="Slow trend EMA; must exceed the fast EMA period." error={regimeErrors.slow_ema_period} />
            <NumberField label="EMA slope lookback" value={draft.regime.indicators.ema_slope_lookback} onChange={(value) => updateIndicator("ema_slope_lookback", value)} min={1} hint="Past-only lookback used to measure fast EMA slope." error={regimeErrors.ema_slope_lookback} />
            <NumberField label="RSI period" value={draft.regime.indicators.rsi_period} onChange={(value) => updateIndicator("rsi_period", value)} min={2} hint={numberToBarsText(draft.regime.indicators.rsi_period)} error={regimeErrors.rsi_period} />
            <NumberField label="RSI trend up threshold" value={draft.regime.indicators.rsi_trend_up_threshold} onChange={(value) => updateIndicator("rsi_trend_up_threshold", value)} min={0} max={100} hint="Trend-up requires RSI at or above this level." error={regimeErrors.rsi_trend_up_threshold} />
            <NumberField label="RSI trend down threshold" value={draft.regime.indicators.rsi_trend_down_threshold} onChange={(value) => updateIndicator("rsi_trend_down_threshold", value)} min={0} max={100} hint="Trend-down requires RSI at or below this level." error={regimeErrors.rsi_trend_down_threshold} />
            <NumberField label="ADX period" value={draft.regime.indicators.adx_period} onChange={(value) => updateIndicator("adx_period", value)} min={2} hint={numberToBarsText(draft.regime.indicators.adx_period)} error={regimeErrors.adx_period} />
            <NumberField label="ADX trend enter threshold" value={draft.regime.indicators.adx_trend_enter_threshold} onChange={(value) => updateIndicator("adx_trend_enter_threshold", value)} min={0} hint="ADX must be at or above this level to enter a trend state." error={regimeErrors.adx_trend_enter_threshold} />
            <NumberField label="ADX trend exit threshold" value={draft.regime.indicators.adx_trend_exit_threshold} onChange={(value) => updateIndicator("adx_trend_exit_threshold", value)} min={0} hint="Trend states remain sticky until ADX drops below this lower level." error={regimeErrors.adx_trend_exit_threshold} />
            <NumberField label="ATR period" value={draft.regime.indicators.atr_period} onChange={(value) => updateIndicator("atr_period", value)} min={2} hint={numberToBarsText(draft.regime.indicators.atr_period)} error={regimeErrors.atr_period} />
            <NumberField label="Volatility window" value={draft.regime.indicators.volatility_window} onChange={(value) => updateIndicator("volatility_window", value)} min={2} hint={numberToBarsText(draft.regime.indicators.volatility_window)} error={regimeErrors.volatility_window} />
            <NumberField label="High-volatility enter percentile" value={draft.regime.indicators.high_volatility_enter_percentile} onChange={(value) => updateIndicator("high_volatility_enter_percentile", value)} min={0} max={1} hint="Range regimes enter high volatility at or above this percentile." error={regimeErrors.high_volatility_enter_percentile} />
            <NumberField label="High-volatility exit percentile" value={draft.regime.indicators.high_volatility_exit_percentile} onChange={(value) => updateIndicator("high_volatility_exit_percentile", value)} min={0} max={1} hint="High volatility stays sticky until percentile drops below this lower level." error={regimeErrors.high_volatility_exit_percentile} />
            <NumberField label="High-volatility ATR pct threshold" value={draft.regime.indicators.high_volatility_atr_pct_threshold ?? undefined} onChange={(value) => updateIndicator("high_volatility_atr_pct_threshold", value ?? null)} min={0} hint="Optional additional confirmation for entering high volatility; set blank to disable." error={regimeErrors.high_volatility_atr_pct_threshold ?? ""} />
          </fieldset>

          <fieldset>
            <legend>Transition gates</legend>
            <NumberField label="Persistence (bars)" value={draft.regime.gates.persistence_bars} onChange={(value) => updateGate("persistence_bars", value)} min={1} hint="Candle-bar count on the selected interval (typically 1-minute bars); not grid-plan epochs." error={regimeErrors.persistence_bars} />
            <NumberField label="Minimum age (bars)" value={draft.regime.gates.minimum_epoch_age_bars} onChange={(value) => updateGate("minimum_epoch_age_bars", value)} min={0} hint="How many bars the current epoch must exist before another transition can fire." error={regimeErrors.minimum_epoch_age_bars} />
            <NumberField label="Cooldown (bars)" value={draft.regime.gates.cooldown_bars} onChange={(value) => updateGate("cooldown_bars", value)} min={0} hint="Bars since the last activated transition; not the last request or blocked attempt." error={regimeErrors.cooldown_bars} />
            <NumberField label="Minimum center shift (ATR multiples)" value={draft.regime.gates.minimum_center_shift_atr} onChange={(value) => updateGate("minimum_center_shift_atr", value)} min={0.000001} hint="Either this center shift OR the range-width threshold may justify a transition." error={regimeErrors.minimum_center_shift_atr} />
            <NumberField label="Minimum range width change (fraction)" value={draft.regime.gates.minimum_range_width_change_fraction} onChange={(value) => updateGate("minimum_range_width_change_fraction", value)} min={0.000001} hint="Either this width change OR the center-shift threshold may justify a transition." error={regimeErrors.minimum_range_width_change_fraction} />
          </fieldset>

          <fieldset>
            <legend>Regime action policy</legend>
            <TextAreaField label="Range normal allowed actions" value={draft.regime.action_policy.range_normal_allowed_actions} onChange={(value) => updatePolicy("range_normal_allowed_actions", value)} hint="Comma-separated actions such as hold or reduce_only_sell." error={regimeErrors.range_normal_allowed_actions} />
            <TextAreaField label="Range high volatility allowed actions" value={draft.regime.action_policy.range_high_volatility_allowed_actions} onChange={(value) => updatePolicy("range_high_volatility_allowed_actions", value)} hint="Comma-separated actions for volatile ranges." error={regimeErrors.range_high_volatility_allowed_actions} />
            <TextAreaField label="Trend up allowed actions" value={draft.regime.action_policy.trend_up_allowed_actions} onChange={(value) => updatePolicy("trend_up_allowed_actions", value)} hint="Comma-separated actions when trend is up." error={regimeErrors.trend_up_allowed_actions} />
            <TextAreaField label="Trend down allowed actions" value={draft.regime.action_policy.trend_down_allowed_actions} onChange={(value) => updatePolicy("trend_down_allowed_actions", value)} hint="Comma-separated actions when trend is down." error={regimeErrors.trend_down_allowed_actions} />
            <TextAreaField label="Uncertain allowed actions" value={draft.regime.action_policy.uncertain_allowed_actions} onChange={(value) => updatePolicy("uncertain_allowed_actions", value)} hint="Comma-separated actions for fail-closed behavior." error={regimeErrors.uncertain_allowed_actions} />
          </fieldset>
        </>
      )}

      <div className="workflow-guide">
        <strong>Payload preview</strong>
        <span>The browser previews the payload, then submits the exact same request to the backend.</span>
      </div>

      <div className="button-row">
        <button type="button" onClick={() => previewPayload()} disabled={!canPreview}>
          Preview submission payload
        </button>
        <button type="button" onClick={() => runBacktest()} disabled={!canRun}>
          Run backtest
        </button>
      </div>

      {!selectionReady && selection?.readiness && (
        <p className="field-help">Strict replay requires ready selection by default. Uncheck the box above to preview a pending selection.</p>
      )}

      {Object.keys(validationErrors).length > 0 && draft?.adaptation_mode === "regime_aware" && (
        <div className="validation-warning" role="alert">
          <strong>Required configuration fields are missing.</strong>
          <ul>
            {Object.entries(validationErrors).map(([key, value]) => <li key={key}>{value}</li>)}
          </ul>
        </div>
      )}

      {payload && (
        <section className="production-data">
          <h2>Payload preview</h2>
          <pre>{JSON.stringify(payload, null, 2)}</pre>
        </section>
      )}

      {runJob && (
        <section className="production-data">
          <h2>Run status</h2>
          <div className="summary-grid">
            <article><span>Status</span><strong>{runJob.status}</strong></article>
            <article><span>Phase</span><strong>{runJob.phase}</strong></article>
            <article><span>Progress</span><strong>{runJob.progress}%</strong></article>
          </div>
          <GridLabAnalysis evidence={runJob.result ?? undefined} />
        </section>
      )}

      <GridLabComparison
        runs={comparisonRuns}
        running={comparisonRunning}
        disabled={!canRun}
        onRunBaselines={runBaselines}
      />
      {comparisonError && <p className="error" role="alert">{comparisonError}</p>}

      {configuration && (
        <p className="field-help">
          Backend regime defaults are loaded from {configuration.regime_defaults.schema_version} with fingerprint {configuration.regime_defaults.fingerprint}.
        </p>
      )}

      <p className="field-help">{barsHint}</p>
    </section>
  );
}
