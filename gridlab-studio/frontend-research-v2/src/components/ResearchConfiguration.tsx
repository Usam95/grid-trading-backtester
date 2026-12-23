import { useCallback, useEffect, useMemo, useState } from "react";

import type {
  ResearchConfigurationCatalogue,
  ResearchConfigurationField,
  ResearchConfigurationPort,
  ResearchConfigurationReview,
  ResearchProject,
} from "../research/port";
import { ProjectError } from "../research/port";

const GUIDED_PATHS = new Set([
  "grid.levels", "grid.spacing", "grid.regime.range_policy", "grid.regime.range_lookback_bars",
  "grid.regime.range_atr_multiplier", "grid.regime.spacing_atr_multiplier",
  "grid.regime.indicators.fast_ema_period", "grid.regime.indicators.slow_ema_period",
  "grid.regime.indicators.adx_period", "grid.regime.indicators.atr_period",
  "grid.regime.gates.persistence_bars", "grid.regime.gates.cooldown_bars",
  "grid.regime.action_policy.range_normal_allowed_actions", "grid.regime.action_policy.range_high_volatility_allowed_actions",
  "grid.regime.action_policy.trend_up_allowed_actions", "grid.regime.action_policy.trend_down_allowed_actions",
  "grid.regime.action_policy.uncertain_allowed_actions",
  "sizing.mode", "sizing.value", "bootstrap.base_fraction", "initial_cash",
  "fees.maker", "fees.taker", "fees.buy_fee_asset", "fill.mode", "constraints.max_gross_exposure_frac",
]);

function readPath(value: Record<string, unknown>, path: string): unknown {
  return path.split(".").reduce<unknown>((current, key) => {
    return current && typeof current === "object" ? (current as Record<string, unknown>)[key] : undefined;
  }, value);
}

function writePath(value: Record<string, unknown>, path: string, next: unknown): Record<string, unknown> {
  const output = structuredClone(value);
  const parts = path.split(".");
  let cursor = output;
  parts.slice(0, -1).forEach((part) => {
    const child = cursor[part];
    cursor[part] = child && typeof child === "object" ? child : {};
    cursor = cursor[part] as Record<string, unknown>;
  });
  cursor[parts[parts.length - 1]] = next;
  return output;
}

function displayValue(value: unknown): string {
  if (Array.isArray(value)) return value.join(", ");
  if (value === undefined || value === null) return "Not reported";
  return String(value);
}

function defaultValues(catalogue: ResearchConfigurationCatalogue): Record<string, unknown> {
  return catalogue.fields.reduce<Record<string, unknown>>((values, field) => {
    if (!field.fixed && field.default_value !== null && field.default_value !== undefined) {
      return writePath(values, field.path, field.default_value);
    }
    return values;
  }, {});
}

function editableValues(effective: Record<string, unknown>, catalogue: ResearchConfigurationCatalogue): Record<string, unknown> {
  return catalogue.fields.reduce<Record<string, unknown>>((values, field) => {
    const value = readPath(effective, field.path);
    return !field.fixed && value !== undefined ? writePath(values, field.path, value) : values;
  }, {});
}

function fieldIsActive(field: ResearchConfigurationField, values: Record<string, unknown>): boolean {
  return (field.active_when ?? []).every((rule) => {
    if (rule.operator !== "equals") return false;
    const controllingValue = readPath(values, rule.path);
    return rule.values.some((allowed) => Object.is(allowed, controllingValue));
  });
}

function eligibility(field: ResearchConfigurationField, active: boolean) {
  if (!active) return "Inactive";
  if (field.fixed) return "Fixed";
  return field.search_eligible ? "Search eligible" : "Manual only";
}

const indicatorHelp: Record<string, string> = {
  fast_ema_period: "How many bars the faster exponential moving average uses. Shorter periods track price changes sooner.",
  slow_ema_period: "The slower moving average provides a longer-term reference for the fast average.",
  ema_slope_lookback: "How far back to compare the moving average to tell whether it is rising or falling.",
  rsi_period: "How many bars the relative strength index (RSI) uses to measure momentum.",
  rsi_trend_up_threshold: "The RSI level used to recognize upward momentum.",
  rsi_trend_down_threshold: "The RSI level used to recognize downward momentum.",
  adx_period: "How many bars the average directional index (ADX) uses to measure trend strength in either direction.",
  adx_trend_enter_threshold: "How strong a trend must be before the classifier can enter a trending state.",
  adx_trend_exit_threshold: "A lower exit threshold helps avoid switching states when trend strength fluctuates near entry.",
  atr_period: "How many bars go into average true range (ATR), a measure of typical price movement.",
  volatility_window: "How much recent history to use when comparing current volatility with past volatility.",
  high_volatility_enter_percentile: "How unusual volatility must be to enter high volatility. For example, 0.8 means the 80th percentile.",
  high_volatility_exit_percentile: "The percentile below which the market can leave the high-volatility state.",
  high_volatility_atr_pct_threshold: "An optional check on typical price movement relative to price. A fraction of 0.01 means 1%.",
};

function explanation(field: ResearchConfigurationField) {
  const prefix = "grid.regime.indicators.";
  if (field.path.startsWith(prefix)) return indicatorHelp[field.path.slice(prefix.length)] ?? field.purpose;
  if (field.path === "grid.spacing") return "Arithmetic uses equal price gaps. Geometric uses equal percentage gaps. ATR uses typical price movement.";
  if (field.path === "grid.levels") return "Number of price levels including both boundaries. More levels in the same range leave less room between trades to cover fees.";
  if (field.value_type === "action_set") return "Choose what the grid may do in this market state. Reduce-only sells can decrease existing base holdings.";
  return field.purpose;
}

export function ResearchConfiguration({
  port,
  project,
  onProjectChange,
  onContinue,
  onSaved,
}: {
  port: ResearchConfigurationPort;
  project: ResearchProject;
  onProjectChange: (project: ResearchProject) => void;
  onContinue?: () => void;
  onSaved?: () => void;
}) {
  const [catalogue, setCatalogue] = useState<ResearchConfigurationCatalogue>();
  const [values, setValues] = useState<Record<string, unknown>>({});
  const [mode, setMode] = useState<"guided" | "advanced" | "explorer">("guided");
  const [query, setQuery] = useState("");
  const [category, setCategory] = useState("");
  const [status, setStatus] = useState("");
  const [review, setReview] = useState<ResearchConfigurationReview>();
  const [current, setCurrent] = useState<ResearchConfigurationReview>();
  const [loading, setLoading] = useState(true);
  const [busy, setBusy] = useState(false);
  const [loadError, setLoadError] = useState<string>();
  const [error, setError] = useState<string>();
  const [saveMessage, setSaveMessage] = useState<string>();
  const [hasDraftChanges, setHasDraftChanges] = useState(false);

  const load = useCallback(async () => {
    setLoading(true); setLoadError(undefined); setError(undefined);
    try {
      const result = await port.loadConfigurationCatalogue(project.id);
      let saved: Awaited<ReturnType<ResearchConfigurationPort["getConfiguration"]>> | undefined;
      try {
        saved = await port.getConfiguration(project.id);
      } catch (reason) {
        // A project without a bound configuration is the normal first state;
        // transport and server failures must remain visible.
        if (!(reason instanceof ProjectError) || reason.kind !== "not_found") throw reason;
      }
      setCatalogue(result);
      setCurrent(saved?.review);
      setValues(saved ? editableValues(saved.review.effective, result) : defaultValues(result));
      setHasDraftChanges(false);
    } catch (reason) {
      setLoadError(reason instanceof Error ? reason.message : "Could not load the configuration catalogue.");
    } finally { setLoading(false); }
  }, [port, project.id]);

  useEffect(() => { void load(); }, [load]);

  const eligibleCount = catalogue?.fields.filter(field => eligibility(field, fieldIsActive(field, values)) === "Search eligible").length;
  const visibleFields = useMemo(() => {
    if (!catalogue) return [];
    if (mode === "explorer") {
      const term = query.trim().toLowerCase();
      return catalogue.fields.filter(field =>
        (!category || category === field.group) &&
        (!status || status === eligibility(field, fieldIsActive(field, values))) &&
        [field.name, field.path, explanation(field), field.group].some(text => text.toLowerCase().includes(term))
      );
    }
    if (mode === "advanced") return catalogue.fields;
    return catalogue.fields.filter((field) => (field.fixed || GUIDED_PATHS.has(field.path)) && fieldIsActive(field, values));
  }, [catalogue, mode, values, category, query, status]);

  const inactiveFields = useMemo(() => {
    if (!catalogue) return [];
    const candidates = mode === "advanced"
      ? catalogue.fields
      : catalogue.fields.filter((field) => field.fixed || GUIDED_PATHS.has(field.path));
    return candidates.filter((field) => !fieldIsActive(field, values));
  }, [catalogue, mode, values]);

  const preview = async () => {
    setBusy(true); setError(undefined); setSaveMessage(undefined);
    try {
      const reviewed = await port.previewConfiguration(project.id, { expected_revision: project.revision, values });
      setReview(reviewed);
      const firstError = reviewed.errors?.[0];
      if (!reviewed.valid && firstError) {
        const fieldId = `config-${firstError.field.replaceAll(".", "-")}`;
        if (mode === "explorer") setMode("advanced");
        requestAnimationFrame(() => document.getElementById(fieldId)?.focus());
      }
    } catch (reason) {
      setError(reason instanceof Error ? reason.message : "The backend could not review this configuration.");
    } finally { setBusy(false); }
  };

  const save = async () => {
    if (!review?.valid) return;
    setBusy(true); setError(undefined); setSaveMessage(undefined);
    try {
      const result = await port.saveConfiguration(project.id, { expected_revision: project.revision, values });
      onProjectChange(result.project);
      setCurrent(result.configuration.review);
      setReview(result.configuration.review);
      setHasDraftChanges(false);
      setSaveMessage(result.staled_dependencies?.includes("benchmark")
        ? "Strategy saved. Choose benchmarks for this version before you run it."
        : "Strategy saved to this project.");
      if (result.project.references?.configuration === result.configuration.configuration_id) onSaved?.();
    } catch (reason) {
      setError(reason instanceof Error ? reason.message : "The backend rejected this configuration.");
      if (reason instanceof Error && /revision|stale/i.test(reason.message)) void load();
    } finally { setBusy(false); }
  };

  if (loading) return <section className="card research-config" aria-busy="true"><p className="muted" role="status">Loading regime-aware configuration catalogue…</p></section>;
  if (loadError) return <section className="card research-config"><h2>Research configuration</h2><p className="inline-error" role="alert">{loadError}</p><button className="button button--primary" type="button" onClick={() => void load()}>Refresh configuration</button></section>;
  if (!catalogue) return null;
  const canContinue = Boolean(current && project.references?.configuration && !hasDraftChanges && onContinue);

  const setValue = (path: string, value: unknown) => {
    setValues((old) => writePath(old, path, value));
    setHasDraftChanges(true);
    setReview(undefined);
    setSaveMessage(undefined);
  };

  return <section className="research-config" aria-labelledby="research-config-heading">
    <div className="page-head research-config__head">
      <div><h2 id="research-config-heading">Strategy settings</h2><p className="page-head__lede">Set how the grid trades and adapts as the market changes. Start with Guided or open Advanced for all settings.</p></div>
      <div className="config-mode" role="group" aria-label="Configuration presentation">
        <button type="button" className={`button ${mode === "guided" ? "button--primary" : "button--ghost"}`} aria-pressed={mode === "guided"} onClick={() => setMode("guided")}>Guided</button>
        <button type="button" className={`button ${mode === "advanced" ? "button--primary" : "button--ghost"}`} aria-pressed={mode === "advanced"} onClick={() => setMode("advanced")}>Advanced</button>
        <button type="button" className={`button ${mode === "explorer" ? "button--primary" : "button--ghost"}`} aria-pressed={mode === "explorer"} onClick={() => setMode("explorer")}>Parameter explorer</button>
      </div>
    </div>

    <div className="config-layout">
      <div className="config-main">
        <div className="config-banner" role="note"><strong>Spot regime-aware strategy</strong><span>One active grid · one symbol · no leverage or shorting. Venue and data identity stay backend-owned.</span></div>
        {mode === "guided" && <p className="config-hint">Guided shows {visibleFields.filter((field) => !field.fixed).length} essential controls with safe starting values. Advanced reveals all {catalogue.fields.length} catalogue fields.</p>}
        {mode === "explorer" ? <section className="card parameter-explorer" aria-label="Parameter filters">
          <strong>{eligibleCount} of {catalogue.fields.length} parameters are Search eligible in this draft</strong>
          <p>Search can vary eligible settings after you save. Manual values stay constant. The backend sets fixed values. Inactive settings depend on other choices.</p>
          <div className="parameter-filters">
            <label>Find a parameter<input type="search" placeholder="Try spacing or RSI" value={query} onChange={event => setQuery(event.target.value)} /></label>
            <label>Category<select value={category} onChange={event => setCategory(event.target.value)}>
              <option value="">All categories</option>
              {catalogue.groups.map(group => <option key={group.name}>{group.name}</option>)}
            </select></label>
            <label>Search eligibility<select value={status} onChange={event => setStatus(event.target.value)}>
              <option value="">All parameters</option>
              <option>Search eligible</option><option>Manual only</option><option>Fixed</option><option>Inactive</option>
            </select></label>
          </div>
          <div className="config-mode">
            <span role="status">{visibleFields.length ? `Showing ${visibleFields.length} of ${catalogue.fields.length}` : "No matching parameters"}</span>
            <button type="button" className="button button--ghost" onClick={() => { setQuery(""); setStatus(""); setCategory(""); }}>Clear filters</button>
          </div>
        </section> : <p className="config-activity" role="status" aria-live="polite" aria-atomic="true">
          {inactiveFields.length === 0
            ? "All displayed controls are active for the current choices."
            : mode === "guided"
              ? `${inactiveFields.length} inactive control${inactiveFields.length === 1 ? "" : "s"} hidden based on the current choices. Advanced keeps them visible with explanations.`
              : `${inactiveFields.length} inactive control${inactiveFields.length === 1 ? "" : "s"} shown disabled with explanations.`}
        </p>}
        {catalogue.groups.map((group) => {
          const fields = group.fields.filter((field) => visibleFields.some((visible) => visible.path === field.path));
          if (!fields.length) return null;
          return <section className="config-group card" key={group.name} aria-labelledby={`config-group-${group.name.replaceAll(" ", "-")}`}>
            <div className="config-group__head"><div><h3 id={`config-group-${group.name.replaceAll(" ", "-")}`}>{group.name}</h3><p>{groupPurpose(group.name)}</p></div><span className="badge">{fields.length} fields</span></div>
            <div className="config-fields">{fields.map((field) => <ConfigField key={field.path} field={field} value={readPath(values, field.path)} active={fieldIsActive(field, values)} error={review?.errors?.find((item) => item.field === field.path)} onChange={(next) => setValue(field.path, next)} />)}</div>
          </section>;
        })}
        {error && <p className="inline-error" role="alert">{error}</p>}
      </div>
      <aside className="card config-review" aria-labelledby="config-review-heading">
        <p className="eyebrow">Before submission</p><h3 id="config-review-heading">Review and save</h3>
        {canContinue && (
          <div className="workflow-next">
            <p><strong>Strategy saved.</strong> Next, choose a baseline to compare it with.</p>
            <button type="button" className="button button--primary" disabled={busy} onClick={onContinue}>Continue to Benchmarks</button>
          </div>
        )}
        {hasDraftChanges && <p className="bound-note">You have unsaved strategy changes. Review and save them before continuing.</p>}
        <p className="config-review__note">Review how these settings will run on your selected data before you save them.</p>
        <button type="button" className={`button ${canContinue ? "button--ghost" : "button--primary"} config-review__preview`} disabled={busy} onClick={() => void preview()}>{busy ? "Reviewing…" : "Review effective configuration"}</button>
        {review && <ReviewPanel review={review} onSave={() => void save()} busy={busy} advancesToBenchmarks={Boolean(onSaved)} />}
        {saveMessage && <p className="save-message" role="status">{saveMessage}</p>}
      </aside>
    </div>
  </section>;
}

function groupPurpose(name: string): string {
  return ({
    "Core grid": "The primary regime-aware grid geometry.", "Range adaptation": "How the active range and rung spacing respond to market conditions.",
    "Regime classifier": "Past-only observations used to classify the current adaptation state.", "Transition policy": "Persistence, hysteresis, and cooldown gates before a new grid plan epoch.",
    "State action policy": "Fail-closed actions for each adaptation state; these are not analytical regime cells.", "Sizing and bootstrap": "Initial base holdings and per-rung allocation.",
    "Costs and execution": "Fees, slippage, candle fill assumptions, and volume participation.", "Risk and constraints": "Inventory, exposure, order, and exit limits.", "Venue rules": "Backend-derived exchange filters and quantization rules.",
  } as Record<string, string>)[name] ?? "Backend-owned strategy controls.";
}

function ConfigField({ field, value, active, error, onChange }: { field: ResearchConfigurationField; value: unknown; active: boolean; error?: { message: string; action?: string }; onChange: (value: unknown) => void }) {
  const id = `config-${field.path.replaceAll(".", "-")}`;
  const helpId = `${id}-help`;
  const errorId = `${id}-error`;
  const inactiveId = `${id}-inactive`;
  const describedBy = `${helpId}${!active ? ` ${inactiveId}` : ""}${error ? ` ${errorId}` : ""}`;
  const editable = !field.fixed && active;
  const shownValue = value === undefined && field.fixed ? field.default_value : value;
  const allowedValues = field.allowed_values ?? [];
  const interactions = field.interactions ?? [];
  const isBoolean = field.unit === "boolean";
  const isEnum = allowedValues.length > 0 && !isBoolean && !Array.isArray(shownValue);
  const isActionSet = Array.isArray(shownValue) && allowedValues.length > 0;
  return <div className={`config-field${field.fixed ? " is-fixed" : ""}${!active ? " is-inactive" : ""}`}>
    <div className="config-field__label"><label htmlFor={id}>{field.name}</label>{field.fixed && <span className="badge">Backend-owned</span>}</div>
    <p id={helpId} className="config-field__purpose">{explanation(field)}</p>
    {isBoolean ? <input id={id} type="checkbox" checked={Boolean(shownValue)} disabled={!editable} aria-invalid={Boolean(error)} aria-describedby={describedBy} onChange={(event) => onChange(event.currentTarget.checked)} /> : isActionSet ? <fieldset id={id} className="config-action-set" aria-describedby={describedBy} aria-invalid={Boolean(error)} tabIndex={-1} disabled={!editable}><legend className="sr-only">Allowed actions for {field.name}</legend>{allowedValues.map((option) => { const action = String(option); const checked = (shownValue as unknown[]).map(String).includes(action); return <label key={action}><input type="checkbox" checked={checked} disabled={!editable} onChange={(event) => { const next = (shownValue as unknown[]).map(String).filter((item) => item !== action); if (event.currentTarget.checked) next.push(action); onChange(next); }} />{actionLabel(action)}</label>; })}</fieldset> : isEnum ? <select id={id} value={String(shownValue ?? "")} disabled={!editable} aria-invalid={Boolean(error)} aria-describedby={describedBy} onChange={(event) => onChange(event.currentTarget.value)}>{allowedValues.map((option) => <option key={String(option)} value={String(option)}>{String(option)}</option>)}</select> : <input id={id} type="number" inputMode="decimal" value={shownValue === undefined || shownValue === null ? "" : String(shownValue)} disabled={!editable} aria-invalid={Boolean(error)} aria-describedby={describedBy} onChange={(event) => { const raw = event.currentTarget.value; onChange(raw === "" ? "" : Number(raw)); }} />}
    {error && <p id={errorId} className="config-field__error">{error.message} {error.action}</p>}
    {!active && <p id={inactiveId} className="config-field__inactive">Inactive: {field.inactive_reason ?? "The current controlling choices do not use this field."}</p>}
    <div className="config-field__meta"><span>{field.unit} · {field.legal_range}</span><span className="badge">{eligibility(field, active)}</span></div>
    <details className="config-field__details"><summary>Why this value matters</summary><dl><div><dt>Default</dt><dd>{displayValue(field.default_value)} · {field.default_source} ({field.default_version})</dd></div><div><dt>Interactions</dt><dd>{interactions.length ? interactions.join(", ") : "None reported"}</dd></div>{field.increase_consequence && <div><dt>Increase</dt><dd>{field.increase_consequence}</dd></div>}{field.decrease_consequence && <div><dt>Decrease</dt><dd>{field.decrease_consequence}</dd></div>}</dl></details>
  </div>;
}

function actionLabel(action: string): string {
  return ({
    hold: "Hold",
    exposure_increasing_buy: "Exposure-increasing buy",
    exposure_increasing_sell: "Exposure-increasing sell",
    reduce_only_sell: "Reduce-only sell",
  } as Record<string, string>)[action] ?? action.replaceAll("_", " ");
}

function ReviewPanel({ review, onSave, busy, advancesToBenchmarks }: { review: ResearchConfigurationReview; onSave: () => void; busy: boolean; advancesToBenchmarks: boolean }) {
  const errors = review.errors ?? [];
  const feasibility = review.derived?.feasibility as { message?: string; status?: string } | undefined;
  return <div className="review-panel" aria-live="polite">
    {feasibility?.message && <section aria-label="Configuration feasibility">
      <strong>{feasibility.status === "limited" ? "Allocation may limit trading" : "Runtime checks required"}</strong>
      <p>{feasibility.message}</p>
    </section>}
    <div className={`review-status ${review.valid ? "is-valid" : "is-invalid"}`}><strong>{review.valid ? "Configuration valid" : "Configuration needs attention"}</strong><span>{review.valid ? "Backend review is ready for immutable save." : `${errors.length} issue${errors.length === 1 ? "" : "s"} returned by the backend.`}</span></div>
    {errors.length > 0 && <ul className="review-errors">{errors.map((error, index) => <li key={`${error.field}-${index}`}><strong>{error.field}</strong>: {error.message}<small>{error.action}</small></li>)}</ul>}
    <dl className="review-kv"><div><dt>Dataset interval</dt><dd>{review.dataset_interval ?? "Not bound"}</dd></div><div><dt>Warm-up</dt><dd>{review.warmup_bars} bars{review.warmup_duration_seconds ? ` · ${review.warmup_duration_seconds}s` : ""}</dd></div><div><dt>Eligible replay start</dt><dd>{review.estimated_eligible_replay_start ? new Date(review.estimated_eligible_replay_start).toLocaleString(undefined, { timeZone: "UTC" }) : "After data binding"}</dd></div><div><dt>Configuration identity</dt><dd className="tnum">{review.configuration_identity ?? "Only after valid review"}</dd></div></dl>
    <details className="review-values"><summary>Compare requested and effective values</summary><pre>{JSON.stringify({ requested: review.requested, effective: review.effective, derived: review.derived }, null, 2)}</pre></details>
    <button type="button" className="button button--primary" disabled={!review.valid || busy} onClick={onSave}>{busy ? "Saving…" : advancesToBenchmarks ? "Save strategy and continue" : "Save and bind configuration"}</button>
  </div>;
}
