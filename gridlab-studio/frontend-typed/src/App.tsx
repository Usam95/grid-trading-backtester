import { useCallback, useEffect, useMemo, useRef, useState, type FormEvent, type ReactNode } from "react";
import { createPortal } from "react-dom";

import { GridLabPanel } from "./gridlab/GridLabPanel";
import { IdentityValue } from "./components/IdentityValue";
import { ResearchProjectShell, PROJECT_STEPS, type ProjectStep } from "./research/ProjectShell";
import type {
  BinanceEurResearchCatalog,
  BinanceDatasetPreview,
  DatasetManifest,
  CanonicalAdaptivePresentation,
  CanonicalAdaptiveRequest,
  FrozenProductionPanel,
  ArchiveSyncJob,
  DatasetBrowserResponse,
  DatasetAnalysisResponse,
  ExperimentsJob,
  ExperimentsJobRequest,
  PanelRobustnessJob,
  PanelRobustnessJobRequest,
  OperatorControlsPresentation,
  ProductionArchiveBacktestBody,
  ResearchPort,
  RunBacktestBody,
  SafetyPosturePresentation,
  StudioBacktestRun,
  StudioBacktestResult,
  StudioConfiguration,
  ResearchJob,
  ResearchJobRequest,
  EvidenceArtifact,
} from "./research/port";

type Workspace = "research" | "operations";
type OperationsView = "command-center" | "qualification" | "reconciliation" | "incidents" | "evidence-audit";

/** The common allocation denominator every Ticket 16 walk-forward fold is measured against. */
const COMMON_ALLOCATION_USDT = 250;
type ResearchMode = "production" | "synthetic";
type ResearchStage = "setup" | "results";
type ResearchView = "experiments" | "grid-lab" | "runs" | "compare" | "data" | "research-jobs" | "evidence-audit" | "candidate-selection" | "projects";

function parseWorkspace(value: string | undefined): Workspace {
  return value === "operations" ? "operations" : "research";
}

function parseResearchView(value: string | undefined): ResearchView {
  return value === "grid-lab" || value === "runs" || value === "compare" || value === "data" || value === "research-jobs" || value === "evidence-audit" || value === "candidate-selection" || value === "projects" ? value : "experiments";
}

function parseOperationsView(value: string | undefined): OperationsView {
  return value === "qualification" || value === "reconciliation" || value === "incidents" || value === "evidence-audit" ? value : "command-center";
}

function parseProjectStep(value: string | undefined): ProjectStep | undefined {
  return (PROJECT_STEPS as readonly string[]).includes(value ?? "") ? (value as ProjectStep) : undefined;
}

type StudioRoute = {
  workspace: Workspace;
  researchView: ResearchView;
  operationsView: OperationsView;
  projectId?: string;
  projectStep?: ProjectStep;
};

function routeFromHash(hash: string): StudioRoute {
  const segments = hash.replace(/^#\/?/, "").split("/").filter(Boolean);
  const workspace = parseWorkspace(segments[0]);
  if (workspace === "operations") {
    return { workspace, researchView: "experiments", operationsView: parseOperationsView(segments[1]) };
  }
  const researchView = parseResearchView(segments[1]);
  if (researchView === "projects") {
    return {
      workspace,
      researchView,
      operationsView: "command-center",
      projectId: segments[2] || undefined,
      projectStep: parseProjectStep(segments[3]),
    };
  }
  return { workspace, researchView, operationsView: "command-center" };
}

type Draft = {
  symbol: string;
  regime: "range" | "trend" | "random";
  bars: number;
  seed: number;
  initialCash: number;
  bootstrapBasePercent: number;
  gridMode: "fixed" | "adaptive";
  boundEntryMode: "absolute" | "percent";
  lower: number;
  upper: number;
  lowerPct: number;
  upperPct: number;
  symmetricBounds: boolean;
  levels: number;
  spacing: "geometric" | "arithmetic";
  quoteSize: number;
  makerFee: number;
  takerFee: number;
  stopLoss: number;
  rangePolicy: "rolling" | "atr";
  lookback: number;
  atrPeriod: number;
  atrMult: number;
  recenterDriftFrac: number;
};

function number(value: number | null | undefined, fallback: number): number {
  return value ?? fallback;
}

// Bounds are always submitted as absolute lower/upper. The percent view expresses
// each bound as a signed distance from a reference (grid center / replay-start
// price), so operators can anchor a grid to the market level it will begin from.
function boundCenter(lower: number, upper: number): number {
  const center = (lower + upper) / 2;
  return center > 0 ? center : 0;
}

function percentBelowCenter(lower: number, upper: number): number {
  const center = boundCenter(lower, upper);
  if (center <= 0) return 8;
  return Number((((center - lower) / center) * 100).toFixed(4));
}

function percentAboveCenter(lower: number, upper: number): number {
  const center = boundCenter(lower, upper);
  if (center <= 0) return 8;
  return Number((((upper - center) / center) * 100).toFixed(4));
}

// Resolve absolute lower/upper from a reference price and the percent offsets.
function boundsFromPercent(referencePrice: number, lowerPct: number, upperPct: number): { lower: number; upper: number } {
  const ref = Number.isFinite(referencePrice) && referencePrice > 0 ? referencePrice : 0;
  return {
    lower: Number((ref * (1 - lowerPct / 100)).toFixed(8)),
    upper: Number((ref * (1 + upperPct / 100)).toFixed(8)),
  };
}

function draftFrom(configuration: StudioConfiguration): Draft {
  const spec = configuration.default_spec;
  return {
    symbol: spec.symbol ?? "BTCUSDT",
    regime: spec.data?.regime ?? "range",
    bars: number(spec.data?.n, 300),
    seed: number(spec.data?.seed, 7),
    initialCash: number(spec.initial_cash, 10_000),
    bootstrapBasePercent: number(spec.bootstrap?.base_fraction, 0) * 100,
    gridMode: spec.grid?.adaptive ? "adaptive" : "fixed",
    boundEntryMode: "absolute",
    lower: number(spec.grid?.lower, 92),
    upper: number(spec.grid?.upper, 108),
    lowerPct: percentBelowCenter(number(spec.grid?.lower, 92), number(spec.grid?.upper, 108)),
    upperPct: percentAboveCenter(number(spec.grid?.lower, 92), number(spec.grid?.upper, 108)),
    symmetricBounds:
      percentBelowCenter(number(spec.grid?.lower, 92), number(spec.grid?.upper, 108))
        === percentAboveCenter(number(spec.grid?.lower, 92), number(spec.grid?.upper, 108)),
    levels: number(spec.grid?.levels, 12),
    spacing:
      spec.grid?.spacing === "geometric" ? "geometric" : "arithmetic",
    quoteSize: number(spec.sizing?.value, 80),
    makerFee: number(spec.fees?.maker, 0.001),
    takerFee: number(spec.fees?.taker, 0.001),
    stopLoss: number(spec.grid?.stop_loss_frac, 0.12),
    rangePolicy: spec.grid?.range_policy === "atr" ? "atr" : "rolling",
    lookback: number(spec.grid?.lookback, 100),
    atrPeriod: number(spec.grid?.atr_period, 14),
    atrMult: number(spec.grid?.atr_mult, 2.0),
    recenterDriftFrac: number(spec.grid?.recenter_drift_frac, 0.25),
  };
}

/**
 * Backend-mirrored pre-submit validation (Ticket 47): every rule here also
 * exists as a real backend rejection (`GridConfig.__post_init__` /
 * `GridSpec._validate_adaptive_combination`) — this only gives faster,
 * field-level feedback. It is not a substitute for backend enforcement.
 */
function validateCommonDraft(draft: Draft, mode: ResearchMode): Record<string, string> {
  const errors: Record<string, string> = {};
  if (mode === "synthetic") {
    if (!Number.isInteger(draft.bars) || draft.bars < 50 || draft.bars > 200_000) {
      errors.bars = "Synthetic bars must be a whole number between 50 and 200,000.";
    }
    if (!Number.isInteger(draft.seed)) {
      errors.seed = "Deterministic seed must be a whole number.";
    }
  }
  if (!Number.isFinite(draft.initialCash) || draft.initialCash <= 0) {
    errors.initialCash = "Initial quote capital must be greater than 0.";
  }
  if (
    !Number.isFinite(draft.bootstrapBasePercent)
    || draft.bootstrapBasePercent < 0
    || draft.bootstrapBasePercent > 100
  ) {
    errors.bootstrapBasePercent = "Seed base inventory must be between 0% and 100%.";
  }
  if (!Number.isInteger(draft.levels) || draft.levels < 2 || draft.levels > 500) {
    errors.levels = "Configured rung prices must be a whole number between 2 and 500.";
  }
  if (!Number.isFinite(draft.quoteSize) || draft.quoteSize <= 0) {
    errors.quoteSize = "Fixed quote per order must be greater than 0.";
  }
  if (!Number.isFinite(draft.makerFee) || draft.makerFee < 0 || draft.makerFee > 0.05) {
    errors.makerFee = "Maker fee fraction must be between 0 and 0.05.";
  }
  if (!Number.isFinite(draft.takerFee) || draft.takerFee < 0 || draft.takerFee > 0.05) {
    errors.takerFee = "Taker fee fraction must be between 0 and 0.05.";
  }
  if (!Number.isFinite(draft.stopLoss) || draft.stopLoss < 0) {
    errors.stopLoss = "Global stop-loss fraction cannot be negative.";
  }
  if (draft.gridMode === "fixed") {
    if (draft.boundEntryMode === "percent") {
      if (!Number.isFinite(draft.lowerPct) || draft.lowerPct <= 0) {
        errors.lowerPct = "Lower offset must be a positive percentage below the reference price.";
      }
      if (!Number.isFinite(draft.upperPct) || draft.upperPct <= 0) {
        errors.upperPct = "Upper offset must be a positive percentage above the reference price.";
      }
    } else {
      if (!Number.isFinite(draft.lower) || draft.lower <= 0) {
        errors.lower = "Lower bound must be greater than 0.";
      }
      if (!Number.isFinite(draft.upper) || draft.upper <= 0) {
        errors.upper = "Upper bound must be greater than 0.";
      } else if (Number.isFinite(draft.lower) && draft.lower >= draft.upper) {
        errors.upper = "Upper bound must be greater than lower bound.";
      }
    }
  }
  return errors;
}

function validateAdaptiveDraft(draft: Draft): Record<string, string> {
  const errors: Record<string, string> = {};
  if (draft.gridMode !== "adaptive") return errors;
  if (!Number.isInteger(draft.lookback) || draft.lookback < 2) {
    errors.lookback = "Lookback must be a whole number of at least 2 bars.";
  }
  if (!Number.isInteger(draft.atrPeriod) || draft.atrPeriod < 2) {
    errors.atrPeriod = "ATR period must be a whole number of at least 2 bars.";
  }
  if (draft.atrPeriod >= draft.lookback) {
    errors.atrPeriod = "ATR period must be less than lookback.";
  }
  if (!Number.isFinite(draft.atrMult) || draft.atrMult <= 0) {
    errors.atrMult = "ATR multiplier must be greater than 0.";
  }
  if (!Number.isFinite(draft.recenterDriftFrac) || draft.recenterDriftFrac < 0) {
    errors.recenterDriftFrac = "Recenter threshold cannot be negative.";
  }
  return errors;
}

function validateDraft(draft: Draft, mode: ResearchMode): Record<string, string> {
  return { ...validateCommonDraft(draft, mode), ...validateAdaptiveDraft(draft) };
}

/**
 * Production replay activates the grid at the market's real start price, which the
 * canonical engine requires to sit strictly inside the grid bounds
 * (`canonical/plan.py`: "reference price must be strictly inside grid bounds").
 * In percent mode with positive offsets this holds by construction, so this only
 * guards the absolute-entry path. Returns a field-level message or undefined.
 */
function productionReferenceError(draft: Draft, replayStartPrice: number | undefined): string | undefined {
  if (draft.gridMode !== "fixed") return undefined;
  if (draft.boundEntryMode !== "absolute") return undefined;
  if (!Number.isFinite(replayStartPrice) || (replayStartPrice ?? 0) <= 0) return undefined;
  const ref = replayStartPrice as number;
  if (!(draft.lower < ref && ref < draft.upper)) {
    return `The replay-start price (${ref.toFixed(ref < 1 ? 6 : 2)}) must be strictly between the lower (${draft.lower.toFixed(draft.lower < 1 ? 6 : 2)}) and upper (${draft.upper.toFixed(draft.upper < 1 ? 6 : 2)}) bounds, so the grid can place buys below and sells above it.`;
  }
  return undefined;
}

function requestFrom(draft: Draft): RunBacktestBody {
  const adaptiveGrid = draft.gridMode === "adaptive";
  return {
    spec: {
      symbol: draft.symbol,
      market_type: "spot",
      initial_cash: draft.initialCash,
      bootstrap: {
        base_fraction: draft.bootstrapBasePercent / 100,
        side: "LONG",
      },
      grid: adaptiveGrid
        ? {
            levels: draft.levels,
            spacing: draft.spacing,
            direction: "neutral",
            adaptive: true,
            range_policy: draft.rangePolicy,
            lookback: draft.lookback,
            atr_period: draft.atrPeriod,
            atr_mult: draft.atrMult,
            recenter_drift_frac: draft.recenterDriftFrac,
            stop_loss_frac: draft.stopLoss,
          }
        : {
            levels: draft.levels,
            lower: draft.lower,
            upper: draft.upper,
            spacing: draft.spacing,
            direction: "neutral",
            adaptive: false,
            stop_loss_frac: draft.stopLoss,
          },
      sizing: { mode: "fixed_quote", value: draft.quoteSize },
      fees: { maker: draft.makerFee, taker: draft.takerFee },
      data: {
        kind: "synthetic",
        n: draft.bars,
        ...(adaptiveGrid ? {} : { start_price: (draft.lower + draft.upper) / 2 }),
        seed: draft.seed,
        regime: draft.regime,
      },
      n_trials: 1,
    },
    options: { include_trades: true, with_report: false },
  };
}

function formatPercent(value: number): string {
  return new Intl.NumberFormat("en", {
    style: "percent",
    minimumFractionDigits: 2,
    maximumFractionDigits: 2,
    signDisplay: "always",
  }).format(value);
}

function formatMoney(value: number, quoteAsset = "USDT"): string {
  return `${new Intl.NumberFormat("en", {
    minimumFractionDigits: 2,
    maximumFractionDigits: 2,
  }).format(value)} ${quoteAsset}`;
}

function formatBytes(value: number): string {
  return `${new Intl.NumberFormat("en-US").format(value)} bytes`;
}

function formatCompactNumber(value: number): string {
  return new Intl.NumberFormat("en", {
    notation: "compact",
    maximumFractionDigits: 1,
  }).format(value);
}

function formatSignedPercent(value: number): string {
  return `${value >= 0 ? "+" : ""}${value.toFixed(2)}%`;
}

function clamp(value: number, min: number, max: number): number {
  return Math.min(Math.max(value, min), max);
}

function buildRungPrices(draft: Draft): number[] {
  const levels = Math.max(2, Math.floor(draft.levels));
  if (draft.spacing === "geometric" && draft.lower > 0 && draft.upper > 0) {
    const ratio = Math.pow(draft.upper / draft.lower, 1 / (levels - 1));
    return Array.from({ length: levels }, (_, index) => draft.lower * Math.pow(ratio, index));
  }
  const step = (draft.upper - draft.lower) / (levels - 1);
  return Array.from({ length: levels }, (_, index) => draft.lower + step * index);
}

function utcDay(iso: string): string {
  return new Date(iso).toISOString().slice(0, 10);
}

function inclusiveEndDay(exclusiveIso: string): string {
  const end = new Date(exclusiveIso);
  end.setUTCDate(end.getUTCDate() - 1);
  return end.toISOString().slice(0, 10);
}

function formatUtcDateTime(iso: string): string {
  const value = new Date(iso);
  const parts = new Intl.DateTimeFormat("en-GB", {
    timeZone: "UTC",
    year: "numeric",
    month: "short",
    day: "2-digit",
    hour: "2-digit",
    minute: "2-digit",
    hour12: false,
  }).formatToParts(value);
  const lookup = Object.fromEntries(parts.map((part) => [part.type, part.value]));
  return `${lookup.day} ${lookup.month} ${lookup.year}, ${lookup.hour}:${lookup.minute} UTC`;
}

function rangeDays(startIso: string, endIso: string): number {
  return Math.round((new Date(endIso).getTime() - new Date(startIso).getTime()) / 86_400_000);
}

function rangeLabel(range: { start: string; end: string }): string {
  return `${formatUtcDateTime(range.start)} → ${formatUtcDateTime(range.end)}`;
}

function rangeChipLabel(range: { start: string; end: string }): string {
  return `${utcDay(range.start)} → ${inclusiveEndDay(range.end)} · ${rangeDays(range.start, range.end)} days`;
}

function anchorDraftToReplayStart(
  draft: Draft,
  replayStartPrice: number,
): Draft {
  if (!Number.isFinite(replayStartPrice) || replayStartPrice <= 0) {
    return draft;
  }
  if (draft.boundEntryMode === "percent") {
    // Percent offsets are the source of truth: re-anchor the absolute bounds to
    // the new replay-start price while preserving the operator's ± offsets.
    const { lower, upper } = boundsFromPercent(replayStartPrice, draft.lowerPct, draft.upperPct);
    return { ...draft, lower, upper };
  }
  const currentCenter = (draft.lower + draft.upper) / 2;
  const safeCenter = currentCenter > 0 ? currentCenter : replayStartPrice;
  const lowerOffset = safeCenter > 0
    ? Math.max(0, (safeCenter - draft.lower) / safeCenter)
    : 0.08;
  const upperOffset = safeCenter > 0
    ? Math.max(0, (draft.upper - safeCenter) / safeCenter)
    : 0.08;
  return {
    ...draft,
    lower: Number((replayStartPrice * (1 - lowerOffset)).toFixed(8)),
    upper: Number((replayStartPrice * (1 + upperOffset)).toFixed(8)),
  };
}

// Builds the illustrative canonical-adaptive seam request for the Decision Insight card.
// `symbol` and `referencePrice`/`activationPrice` are the only fields anchored to the
// operator's actual selection (selected symbol + real replay-start price in production
// mode); the remaining venue-rule-ish fields are generic placeholders because per-symbol
// venue rules are not yet exposed to the frontend (see Ticket 42).
function canonicalAdaptiveRequestFor(symbol: string, referencePrice: number): CanonicalAdaptiveRequest {
  const price = Number.isFinite(referencePrice) && referencePrice > 0 ? referencePrice : 100;
  const formatted = price.toFixed(price < 1 ? 8 : 2);
  return {
    symbol,
    decision_time: "2025-01-02T00:00:00Z",
    trend: "0.0000",
    volatility: "0.0100",
    reference_price: formatted,
    activation_price: formatted,
    event_time: null,
    observed_count: 24,
    sequence_end: 24,
    spacing: "GEOMETRIC",
    venue_environment: "production",
    tick_size: "0.01",
    step_size: "0.00001",
    minimum_price: "0.01",
    maximum_price: null,
    minimum_quantity: "0.00010",
    maximum_quantity: null,
    minimum_notional: "5.00",
    maximum_notional: null,
    max_open_orders: null,
    foreign_open_orders: 0,
    symbol_status: "TRADING",
    spot_trading_allowed: true,
    limit_maker_supported: true,
    contradictory_rules: false,
    bootstrap_complete: false,
    bootstrap_confirmed_base: "0",
    bootstrap_evidence_id: null,
    complete: true,
    evidence_quality: "ADMITTED",
  };
}

function isMidnightUtc(iso: string): boolean {
  const value = new Date(iso);
  return value.getUTCHours() === 0 && value.getUTCMinutes() === 0 && value.getUTCSeconds() === 0;
}

function friendlyRangeExplanation(range: { start: string; end: string }): string {
  if (isMidnightUtc(range.start) && isMidnightUtc(range.end)) {
    return "This range starts and ends on clean UTC day boundaries, so it behaves like a normal date window.";
  }
  return "This range begins or ends mid-day because the first or last verified candle we actually hold does not line up with midnight UTC.";
}

function sameRange(
  left: { start: string; end: string },
  right: { start: string; end: string },
): boolean {
  return left.start === right.start && left.end === right.end;
}

function rangeKey(range: { start: string; end: string }): string {
  return `${range.start}|${range.end}`;
}

function summarizeRangeSet(ranges: Array<{ start: string; end: string }>): string {
  return ranges.map((range) => rangeChipLabel(range)).join(" · ");
}

function strictReplayBoundaryExplanation(
  analysisRanges: Array<{ start: string; end: string }>,
  verifiedRanges: Array<{ start: string; end: string }>,
): string | null {
  if (analysisRanges.length === 0 || verifiedRanges.length === 0) {
    return null;
  }
  if (
    analysisRanges.length === verifiedRanges.length
    && analysisRanges.every((range, index) => sameRange(range, verifiedRanges[index]!))
  ) {
    return null;
  }
  return `Data can inspect downloaded coverage ${summarizeRangeSet(analysisRanges)}. Experiments only offers strict replay windows ${summarizeRangeSet(verifiedRanges)} because any month with source gaps or excluded malformed official rows stays descriptive-only until continuity is repaired.`;
}

function expectedCandleCount(range?: { start: string; end: string }): number {
  if (!range) return 0;
  return Math.max(Math.round((new Date(range.end).getTime() - new Date(range.start).getTime()) / 60_000), 0);
}

// Experiments jobs auto-reattach on page load so an operator can refresh mid-run
// and keep watching their own job. That reattachment must be scoped to jobs this
// browser actually started; otherwise an unrelated or orphaned in-flight job (the
// globally most-recently-updated row in the shared job store) would falsely show
// "Job running…" and disable the run button for every visitor. We remember the
// ids this browser submitted and only reattach to an *active* job when we own it.
const OWNED_EXPERIMENTS_JOBS_KEY = "gridlab.studio.ownedExperimentsJobs";

function readOwnedExperimentsJobIds(): string[] {
  try {
    const raw = window.localStorage.getItem(OWNED_EXPERIMENTS_JOBS_KEY);
    const parsed: unknown = raw ? JSON.parse(raw) : [];
    return Array.isArray(parsed) ? parsed.filter((value): value is string => typeof value === "string") : [];
  } catch {
    return [];
  }
}

function rememberOwnedExperimentsJobId(jobId: string): void {
  try {
    const next = [jobId, ...readOwnedExperimentsJobIds().filter((value) => value !== jobId)].slice(0, 50);
    window.localStorage.setItem(OWNED_EXPERIMENTS_JOBS_KEY, JSON.stringify(next));
  } catch {
    // Storage may be unavailable (private mode / disabled); reattachment simply
    // degrades to "terminal jobs only", which never disables the run button.
  }
}

function experimentJobRoute(jobId: string): string {
  return `#/research/experiments/jobs/${jobId}`;
}

function panelRobustnessJobRoute(jobId: string): string {
  return `#/research/evidence-audit/panel-jobs/${jobId}`;
}

function activeExperimentsJob(job?: ExperimentsJob): boolean {
  return job !== undefined && !["COMPLETED", "CANCELLED", "FAILED"].includes(job.status);
}

function activePanelRobustnessJob(job?: PanelRobustnessJob): boolean {
  return job !== undefined && !["COMPLETED", "CANCELLED", "FAILED"].includes(job.status);
}

function activeResearchJob(job?: ResearchJob): boolean {
  return job !== undefined && !["COMPLETED", "CANCELLED", "FAILED"].includes(job.status);
}

function NumberField({
  label,
  value,
  onChange,
  min,
  max,
  step = 1,
  hint,
  error,
  id,
}: {
  label: string;
  value: number;
  onChange(value: number): void;
  min?: number;
  max?: number;
  step?: number;
  hint?: string;
  error?: string;
  id?: string;
}) {
  // Native `<input type="number">` renders its displayed value using the OS/browser locale
  // (e.g. a comma decimal separator), even though every other price on this page always uses
  // a dot. A plain text input under our own control keeps the dot separator consistent
  // everywhere, while still tolerating a pasted/typed comma as a decimal separator.
  const [text, setText] = useState(() => String(value));
  const fieldId = id ?? `field-${label.replace(/\s+/g, "-").toLowerCase()}`;
  const boundaryError = !error && typeof min === "number" && value < min
    ? `${label} must be at least ${min}.`
    : !error && typeof max === "number" && value > max
      ? `${label} must be at most ${max}.`
      : undefined;
  const fieldError = error ?? boundaryError;
  const hintId = hint ? `${fieldId}-hint` : undefined;
  const errorId = fieldError ? `${fieldId}-error` : undefined;
  const describedBy = [hintId, errorId].filter(Boolean).join(" ") || undefined;

  useEffect(() => {
    setText((current) => (Number(current.replace(",", ".")) === value ? current : String(value)));
  }, [value]);

  function commit(raw: string) {
    setText(raw);
    const normalized = raw.trim().replace(",", ".");
    if (normalized === "") return;
    const parsed = Number(normalized);
    if (!Number.isFinite(parsed)) return;
    onChange(parsed);
  }

  return (
    <label htmlFor={fieldId} className={fieldError ? "field-invalid" : undefined}>
      {label}
      <input
        id={fieldId}
        type="text"
        inputMode="decimal"
        aria-describedby={describedBy}
        aria-invalid={fieldError ? true : undefined}
        value={text}
        onChange={(event) => commit(event.currentTarget.value)}
        onBlur={() => setText(String(value))}
      />
      {hint && <small id={hintId} className="field-hint">{hint}</small>}
      {fieldError && <small id={errorId} className="field-error" role="alert">{fieldError}</small>}
    </label>
  );
}


function ExpandableInfo({
  title,
  children,
  defaultOpen = false,
}: {
  title: string;
  children: ReactNode;
  defaultOpen?: boolean;
}) {
  return (
    <details className="expandable-info" open={defaultOpen}>
      <summary>{title}</summary>
      <div>{children}</div>
    </details>
  );
}

function ModeSelector({
  mode,
  onChange,
}: {
  mode: ResearchMode;
  onChange(mode: ResearchMode): void;
}) {
  return (
    <section className="mode-selector" aria-label="Backtest mode">
      <button
        type="button"
        className={mode === "production" ? "mode-card selected" : "mode-card"}
        onClick={() => onChange("production")}
      >
        <div className="mode-card-top">
          <span className="mode-badge">Production replay</span>
          <span className="mode-status">{mode === "production" ? "Selected" : "Available"}</span>
        </div>
        <strong>Use locally verified EUR history</strong>
        <p>Pick a real symbol and verified range, then run the strategy on stored production candles.</p>
      </button>
      <button
        type="button"
        className={mode === "synthetic" ? "mode-card selected" : "mode-card"}
        onClick={() => onChange("synthetic")}
      >
        <div className="mode-card-top">
          <span className="mode-badge">Synthetic sandbox</span>
          <span className="mode-status">{mode === "synthetic" ? "Selected" : "Available"}</span>
        </div>
        <strong>Experiment quickly with synthetic data</strong>
        <p>Try parameter ideas fast before spending time on a reality-anchored replay.</p>
      </button>
    </section>
  );
}

function WorkflowSteps({ stage, setupBlocked }: { stage: ResearchStage; setupBlocked?: boolean }) {
  return (
    <ol className="workflow-steps" aria-label="Experiment workflow">
      <li className={stage === "setup" ? (setupBlocked ? "active blocked" : "active") : "complete"}>
        <span>1</span><div><strong>Set up</strong><small>{setupBlocked ? "Blocked — choose a locally synchronized symbol and verified range before running" : "Choose data and strategy inputs"}</small></div>
      </li>
      <li className={stage === "results" ? "active" : "next"}>
        <span>2</span><div><strong>Review result</strong><small>Understand outcome and evidence</small></div>
      </li>
      <li className="next">
        <span>3</span><div><strong>Continue research</strong><small>Compare runs or inspect jobs</small></div>
      </li>
    </ol>
  );
}

function StrategyFields({
  configuration,
  draft,
  update,
  patch,
  mode,
  referencePrice,
}: {
  configuration: StudioConfiguration;
  draft: Draft;
  update: <K extends keyof Draft>(key: K, value: Draft[K]) => void;
  patch: (partial: Partial<Draft>) => void;
  mode: ResearchMode;
  referencePrice?: number;
}) {
  const commonErrors = validateCommonDraft(draft, mode);
  return (
    <div className="sections cleaner">
      <fieldset>
        <legend><b>01</b> Market {mode === "synthetic" ? "& scenario" : "& data"}</legend>
        <label>Symbol<input
          aria-label="Symbol"
          value={draft.symbol}
          disabled={mode === "production"}
          readOnly={mode === "production"}
          title={mode === "production" ? "Change the symbol using the EUR production symbol selector above." : undefined}
          onChange={(e) => update("symbol", e.currentTarget.value.toUpperCase())}
        /></label>
        {mode === "synthetic" && <>
          <label>Scenario<select value={draft.regime} onChange={(e) => update("regime", e.currentTarget.value as Draft["regime"])}>{configuration.data_regimes.map((item) => <option key={item}>{item}</option>)}</select></label>
          <NumberField label="Synthetic bars" min={50} max={200_000} value={draft.bars} onChange={(v) => update("bars", v)} error={commonErrors.bars} />
          <NumberField label="Deterministic seed" value={draft.seed} onChange={(v) => update("seed", v)} error={commonErrors.seed} />
        </>}
        {mode === "production" && <p className="note">The verified symbol and replay window are selected above from the local EUR archive; this field mirrors that selection and cannot be edited directly.</p>}
      </fieldset>
      <fieldset>
        <legend><b>02</b> Grid setup</legend>
        <NumberField label="Initial quote capital" min={0.01} value={draft.initialCash} onChange={(v) => update("initialCash", v)} error={commonErrors.initialCash} />
        <NumberField
          label="Seed base inventory (%)"
          min={0}
          max={100}
          step={5}
          value={draft.bootstrapBasePercent}
          onChange={(v) => update("bootstrapBasePercent", v)}
          error={commonErrors.bootstrapBasePercent}
        />
        <div
          className="grid-mode-toggle"
          role="radiogroup"
          aria-label="Grid range mode"
        >
          <button
            type="button"
            role="radio"
            aria-checked={draft.gridMode === "fixed"}
            className={draft.gridMode === "fixed" ? "mode-toggle-option selected" : "mode-toggle-option"}
            onClick={() => update("gridMode", "fixed")}
          >
            <span className="mode-toggle-badge">Fixed grid</span>
            <small>One lower/upper bound for the whole run.</small>
          </button>
          <button
            type="button"
            role="radio"
            aria-checked={draft.gridMode === "adaptive"}
            className={draft.gridMode === "adaptive" ? "mode-toggle-option selected" : "mode-toggle-option"}
            onClick={() => update("gridMode", "adaptive")}
          >
            <span className="mode-toggle-badge">Adaptive grid</span>
            <small>Range is derived and re-centred as the market moves.</small>
          </button>
        </div>
        {draft.gridMode === "fixed" ? (
          mode === "production" ? (
            <FixedBoundEntry
              draft={draft}
              update={update}
              patch={patch}
              referencePrice={referencePrice}
              errors={commonErrors}
            />
          ) : (
            <>
              <NumberField label="Lower bound" min={0.01} step={0.01} value={draft.lower} onChange={(v) => update("lower", v)} error={commonErrors.lower} />
              <NumberField label="Upper bound" min={0.01} step={0.01} value={draft.upper} onChange={(v) => update("upper", v)} error={commonErrors.upper} />
            </>
          )
        ) : (
          <AdaptiveGridFields draft={draft} update={update} />
        )}
        <NumberField label="Configured rung prices" min={2} max={500} value={draft.levels} onChange={(v) => update("levels", v)} error={commonErrors.levels} />
        <label>Spacing<select value={draft.spacing} onChange={(e) => update("spacing", e.currentTarget.value as Draft["spacing"])}>{configuration.spacing.map((item) => <option key={item}>{item}</option>)}</select></label>
        <NumberField label="Fixed quote per order" min={0.01} step={0.01} value={draft.quoteSize} onChange={(v) => update("quoteSize", v)} error={commonErrors.quoteSize} />
        <p className="note">Seed a share of starting capital into base inventory before placing the ladder. 0% starts flat; a positive value backs sell rungs from the first bar.</p>
      </fieldset>
      <fieldset>
        <legend><b>03</b> Costs</legend>
        <NumberField label="Maker fee fraction" min={0} max={0.05} step={0.0001} value={draft.makerFee} onChange={(v) => update("makerFee", v)} error={commonErrors.makerFee} />
        <NumberField label="Taker fee fraction" min={0} max={0.05} step={0.0001} value={draft.takerFee} onChange={(v) => update("takerFee", v)} error={commonErrors.takerFee} />
        <p className="note">The backend applies costs and execution semantics. This view still uses simulated candle execution, not live venue evidence.</p>
      </fieldset>
      <fieldset>
        <legend><b>04</b> Safety limits</legend>
        <NumberField label="Global stop-loss fraction" min={0} step={0.01} value={draft.stopLoss} onChange={(v) => update("stopLoss", v)} error={commonErrors.stopLoss} />
        <p className="note">
          {draft.gridMode === "adaptive"
            ? "Adaptive Spot only, neutral direction. No leverage, shorting, or live activation is available here. Adaptive re-centring is a range change, not a profit guarantee."
            : "Static neutral Spot only. No leverage, shorting, compounding, or live activation is available here."}
        </p>
      </fieldset>
    </div>
  );
}

function FixedBoundEntry({
  draft,
  update,
  patch,
  referencePrice,
  errors,
}: {
  draft: Draft;
  update: <K extends keyof Draft>(key: K, value: Draft[K]) => void;
  patch: (partial: Partial<Draft>) => void;
  referencePrice?: number;
  errors: Record<string, string>;
}) {
  const hasReference = Number.isFinite(referencePrice) && (referencePrice ?? 0) > 0;
  const ref = hasReference ? (referencePrice as number) : 0;
  const decimals = ref > 0 && ref < 1 ? 6 : 2;
  const center = boundCenter(draft.lower, draft.upper);
  const anchor = hasReference ? ref : center;
  const referenceInside = !hasReference || (draft.lower < ref && ref < draft.upper);
  const referenceMessage = productionReferenceError(draft, referencePrice);

  const switchEntryMode = (next: Draft["boundEntryMode"]) => {
    if (next === draft.boundEntryMode) return;
    if (next === "percent") {
      const lowerPct = anchor > 0 ? Math.max(0, ((anchor - draft.lower) / anchor) * 100) : draft.lowerPct;
      const upperPct = anchor > 0 ? Math.max(0, ((draft.upper - anchor) / anchor) * 100) : draft.upperPct;
      const lp = Number(lowerPct.toFixed(4));
      const up = Number(upperPct.toFixed(4));
      patch({ boundEntryMode: "percent", lowerPct: lp, upperPct: up, symmetricBounds: lp === up });
    } else {
      patch({ boundEntryMode: "absolute" });
    }
  };

  const setPercent = (side: "lower" | "upper", pct: number) => {
    const symmetric = draft.symmetricBounds;
    const lowerPct = side === "lower" ? pct : (symmetric ? pct : draft.lowerPct);
    const upperPct = side === "upper" ? pct : (symmetric ? pct : draft.upperPct);
    const bounds = boundsFromPercent(anchor, lowerPct, upperPct);
    patch({ lowerPct, upperPct, lower: bounds.lower, upper: bounds.upper });
  };

  const toggleSymmetric = (next: boolean) => {
    if (!next) {
      patch({ symmetricBounds: false });
      return;
    }
    const bounds = boundsFromPercent(anchor, draft.lowerPct, draft.lowerPct);
    patch({ symmetricBounds: true, upperPct: draft.lowerPct, lower: bounds.lower, upper: bounds.upper });
  };

  const centerOnReference = () => {
    if (anchor <= 0) return;
    const halfWidthPct = Number(Math.max(0, (((draft.upper - draft.lower) / 2) / anchor) * 100).toFixed(4));
    const bounds = boundsFromPercent(anchor, halfWidthPct, halfWidthPct);
    patch({ lower: bounds.lower, upper: bounds.upper, lowerPct: halfWidthPct, upperPct: halfWidthPct, symmetricBounds: true });
  };

  return (
    <div className="fixed-bound-entry">
      <div className="bound-reference" aria-live="polite">
        <div>
          <span>Reference (replay-start) price</span>
          <strong>{hasReference ? `${ref.toFixed(decimals)} EUR` : "Select a verified range"}</strong>
        </div>
        <div>
          <span>Grid center</span>
          <strong>{center > 0 ? center.toFixed(decimals) : "—"}</strong>
        </div>
        <div>
          <span>Configured width</span>
          <strong>{center > 0 ? `${(((draft.upper - draft.lower) / center) * 100).toFixed(2)}%` : "—"}</strong>
        </div>
      </div>

      <div className="bound-entry-toggle" role="radiogroup" aria-label="Bound entry mode">
        <button
          type="button"
          role="radio"
          aria-checked={draft.boundEntryMode === "absolute"}
          className={draft.boundEntryMode === "absolute" ? "selected" : ""}
          onClick={() => switchEntryMode("absolute")}
        >
          Absolute prices
        </button>
        <button
          type="button"
          role="radio"
          aria-checked={draft.boundEntryMode === "percent"}
          className={draft.boundEntryMode === "percent" ? "selected" : ""}
          onClick={() => switchEntryMode("percent")}
        >
          % around start price
        </button>
      </div>

      {draft.boundEntryMode === "percent" ? (
        <>
          <NumberField
            label="Lower offset (% below start)"
            min={0.01}
            step={0.5}
            value={draft.lowerPct}
            onChange={(v) => setPercent("lower", v)}
            error={errors.lowerPct}
            hint="Distance of the lowest buy rung below the replay-start price."
          />
          <NumberField
            label="Upper offset (% above start)"
            min={0.01}
            step={0.5}
            value={draft.upperPct}
            onChange={(v) => setPercent("upper", v)}
            error={errors.upperPct}
            hint="Distance of the highest sell rung above the replay-start price."
          />
          <label className="bound-symmetric">
            <input
              type="checkbox"
              checked={draft.symmetricBounds}
              onChange={(e) => toggleSymmetric(e.currentTarget.checked)}
            />
            Keep symmetric (mirror the lower and upper offsets)
          </label>
          <p className="field-help">
            Resolved bounds: lower {draft.lower.toFixed(decimals)} · upper {draft.upper.toFixed(decimals)}.
            Positive offsets keep the start price strictly inside the grid, so an adaptive/fixed run
            cannot be rejected for the reference price landing on a bound.
          </p>
        </>
      ) : (
        <>
          <NumberField label="Lower bound" min={0.01} step={0.01} value={draft.lower} onChange={(v) => update("lower", v)} error={errors.lower} />
          <NumberField label="Upper bound" min={0.01} step={0.01} value={draft.upper} onChange={(v) => update("upper", v)} error={errors.upper} />
          <div className="bound-actions">
            <button type="button" className="ghost" onClick={centerOnReference} disabled={!hasReference}>
              Center on start price
            </button>
          </div>
          {referenceMessage && <p className="field-error" role="alert">{referenceMessage}</p>}
          {!referenceMessage && hasReference && referenceInside && (
            <p className="field-help">
              The replay-start price {ref.toFixed(decimals)} is inside the grid — buys rest below it and sells above it.
            </p>
          )}
        </>
      )}
    </div>
  );
}

function AdaptiveGridFields({
  draft,
  update,
}: {
  draft: Draft;
  update: <K extends keyof Draft>(key: K, value: Draft[K]) => void;
}) {
  const errors = validateAdaptiveDraft(draft);
  return (
    <div className="adaptive-grid-fields">
      <p className="note" id="adaptive-grid-explainer">
        Adaptive grids rebuild their operating range when market conditions move materially.
        The first adaptive range is created only after warm-up — future candles never influence
        an earlier range. Re-centring cancels the old grid epoch and creates a new one; existing
        inventory is preserved, not reset. Adaptive does not mean safer or more profitable.
      </p>
      <label htmlFor="range-policy-select">
        Range policy
        <select
          id="range-policy-select"
          aria-describedby="adaptive-grid-explainer"
          value={draft.rangePolicy}
          onChange={(e) => update("rangePolicy", e.currentTarget.value as Draft["rangePolicy"])}
        >
          <option value="rolling">Rolling (Donchian high/low over lookback)</option>
          <option value="atr">ATR (volatility band around a moving center)</option>
        </select>
      </label>
      <NumberField
        label="Lookback (bars)"
        min={2}
        value={draft.lookback}
        onChange={(v) => update("lookback", v)}
        hint="How many past bars the range is derived from."
        error={errors.lookback}
      />
      {draft.rangePolicy === "atr" && (
        <>
          <NumberField
            label="ATR period (bars)"
            min={2}
            value={draft.atrPeriod}
            onChange={(v) => update("atrPeriod", v)}
            hint="Must be less than lookback."
            error={errors.atrPeriod}
          />
          <NumberField
            label="ATR multiplier"
            min={0.01}
            step={0.1}
            value={draft.atrMult}
            onChange={(v) => update("atrMult", v)}
            hint="Half-width of the range = multiplier × ATR."
            error={errors.atrMult}
          />
        </>
      )}
      <NumberField
        label="Recenter threshold (fraction of range width)"
        min={0}
        step={0.01}
        value={draft.recenterDriftFrac}
        onChange={(v) => update("recenterDriftFrac", v)}
        hint="Price must drift this far past a bound before the grid re-centres."
        error={errors.recenterDriftFrac}
      />
    </div>
  );
}

function ProductionSetupGuidance({
  draft,
  selectedCatalogSymbol,
  selectedRange,
}: {
  draft: Draft;
  selectedCatalogSymbol?: BinanceEurResearchCatalog["symbols"][number];
  selectedRange?: FrozenProductionPanel["datasets"][number]["verified_ranges"][number];
}) {
  const centerPrice = (draft.lower + draft.upper) / 2;
  const replayStartPrice = selectedRange ? Number(selectedRange.start_open_price) : null;
  const replayEndPrice = selectedRange ? Number(selectedRange.end_close_price) : null;
  if (draft.gridMode === "adaptive") {
    const warmupBars = draft.rangePolicy === "atr" ? Math.max(draft.lookback, draft.atrPeriod) : draft.lookback;
    return (
      <section className="setup-guidance" aria-labelledby="setup-guidance-heading">
        <div className="result-heading">
          <div>
            <p className="eyebrow">Backtest setup context</p>
            <h3 id="setup-guidance-heading">Adaptive grid — range is derived after warm-up</h3>
            <p className="section-copy">
              In adaptive mode the engine derives the operating range from market data; there are no
              fixed lower/upper bounds to preview. The first range is created only after the warm-up
              window, and future candles never influence an earlier range.
            </p>
          </div>
          <span className="mode-badge adaptive">Adaptive grid</span>
        </div>
        <div className="summary-grid setup-guidance-grid">
          <article>
            <span>Replay-start price</span>
            <strong>{replayStartPrice !== null ? `${replayStartPrice.toFixed(2)} EUR` : "Unavailable"}</strong>
          </article>
          <article>
            <span>Replay-end close</span>
            <strong>{replayEndPrice !== null ? `${replayEndPrice.toFixed(2)} EUR` : "Unavailable"}</strong>
          </article>
          <article>
            <span>Range policy</span>
            <strong>{draft.rangePolicy === "atr" ? "ATR volatility band" : "Rolling Donchian"}</strong>
          </article>
          <article>
            <span>Warm-up window</span>
            <strong>{warmupBars} bars</strong>
          </article>
        </div>
        <div className="selected-range-card">
          <div>
            <span>Replay window</span>
            <strong>{selectedRange ? `${rangeDays(selectedRange.start, selectedRange.end)} days` : "Not selected"}</strong>
            <p>{selectedRange ? rangeLabel(selectedRange) : "Choose a verified range to see the exact replay window."}</p>
          </div>
          <div>
            <span>Market quality</span>
            <strong>{selectedCatalogSymbol ? `#${selectedCatalogSymbol.liquidity_rank} official liquidity rank` : "Waiting for symbol"}</strong>
            <p>
              {selectedCatalogSymbol
                ? `${formatCompactNumber(Number(selectedCatalogSymbol.liquidity.median_daily_quote_volume))} EUR median daily volume · ${selectedCatalogSymbol.liquidity.current_spread_bps} bps spread snapshot.`
                : "Select a symbol to inspect its stored production history."}
            </p>
          </div>
          <div>
            <span>Re-centring</span>
            <strong>Cancels and rebuilds the epoch</strong>
            <p>When price drifts past the recenter threshold, the old grid epoch is cancelled and a new one is created. Existing inventory is preserved, not reset.</p>
          </div>
        </div>
      </section>
    );
  }
  const centerVsReplayStart = replayStartPrice && replayStartPrice > 0
    ? ((centerPrice - replayStartPrice) / replayStartPrice) * 100
    : null;
  const lowerDistance = centerPrice > 0 ? ((draft.lower - centerPrice) / centerPrice) * 100 : 0;
  const upperDistance = centerPrice > 0 ? ((draft.upper - centerPrice) / centerPrice) * 100 : 0;
  const rangeWidth = centerPrice > 0 ? ((draft.upper - draft.lower) / centerPrice) * 100 : 0;
  const rungPrices = buildRungPrices(draft);
  const lowest = Math.min(...rungPrices);
  const highest = Math.max(...rungPrices);

  return (
    <section className="setup-guidance" aria-labelledby="setup-guidance-heading">
      <div className="result-heading">
        <div>
          <p className="eyebrow">Backtest setup context</p>
          <h3 id="setup-guidance-heading">Configure the grid with market context</h3>
          <p className="section-copy">
            This panel now shows the actual replay-start price from the selected verified local range, so you can anchor the grid to the market level that the backtest will really begin from.
          </p>
        </div>
      </div>

      <div className="summary-grid setup-guidance-grid">
        <article>
          <span>Replay-start price</span>
          <strong>{replayStartPrice !== null ? `${replayStartPrice.toFixed(2)} EUR` : "Unavailable"}</strong>
        </article>
        <article>
          <span>Replay-end close</span>
          <strong>{replayEndPrice !== null ? `${replayEndPrice.toFixed(2)} EUR` : "Unavailable"}</strong>
        </article>
        <article>
          <span>Configured grid center</span>
          <strong>{centerPrice.toFixed(2)} EUR</strong>
        </article>
        <article>
          <span>Center vs replay start</span>
          <strong>{centerVsReplayStart !== null ? formatSignedPercent(centerVsReplayStart) : "Unavailable"}</strong>
        </article>
      </div>

      <div className="summary-grid setup-guidance-grid secondary">
        <article>
          <span>Configured width</span>
          <strong>{rangeWidth.toFixed(2)}%</strong>
        </article>
        <article>
          <span>Lower vs center</span>
          <strong>{formatSignedPercent(lowerDistance)}</strong>
        </article>
        <article>
          <span>Upper vs center</span>
          <strong>{formatSignedPercent(upperDistance)}</strong>
        </article>
        <article>
          <span>Starting candle</span>
          <strong>{selectedRange ? formatUtcDateTime(selectedRange.start) : "Unavailable"}</strong>
        </article>
      </div>

      <div className="ladder-preview-card">
        <div className="ladder-preview-copy">
          <span>Mini ladder preview</span>
          <strong>{draft.levels} configured rung prices · {draft.spacing} spacing</strong>
          <p>
            This is a simple visual preview of where the ladder lands between your lower and upper bounds. The highlighted marker is your configured grid center, while the replay-start price above tells you where the selected backtest window actually begins.
          </p>
        </div>
        <div className="ladder-rail" aria-label="Grid rung preview">
          <div
            className="ladder-center-marker"
            style={{ left: `${clamp(((centerPrice - lowest) / Math.max(highest - lowest, 0.000001)) * 100, 0, 100)}%` }}
          >
            <span>Center {centerPrice.toFixed(2)}</span>
          </div>
          {rungPrices.map((price, index) => {
            const position = clamp(((price - lowest) / Math.max(highest - lowest, 0.000001)) * 100, 0, 100);
            const side = price <= centerPrice ? "Buy side" : "Sell side";
            return (
              <div
                key={`${price}-${index}`}
                className={price <= centerPrice ? "rung-dot buy" : "rung-dot sell"}
                style={{ left: `${position}%` }}
                title={`Rung ${index + 1}: ${price.toFixed(2)} EUR · ${side}`}
              >
                <span>{index + 1}</span>
              </div>
            );
          })}
        </div>
        <div className="ladder-scale">
          <span>Lower {draft.lower.toFixed(2)}</span>
          <span>Upper {draft.upper.toFixed(2)}</span>
        </div>
      </div>

      <div className="rung-chip-list" aria-label="Rung price list">
        {rungPrices.map((price, index) => (
          <span key={`chip-${price}-${index}`} className={price <= centerPrice ? "rung-chip buy" : "rung-chip sell"}>
            {index + 1}: {price.toFixed(2)}
          </span>
        ))}
      </div>

      <div className="selected-range-card">
        <div>
          <span>Replay window</span>
          <strong>{selectedRange ? `${rangeDays(selectedRange.start, selectedRange.end)} days` : "Not selected"}</strong>
          <p>{selectedRange ? rangeLabel(selectedRange) : "Choose a verified range to see the exact replay window."}</p>
        </div>
        <div>
          <span>Market quality</span>
          <strong>{selectedCatalogSymbol ? `#${selectedCatalogSymbol.liquidity_rank} official liquidity rank` : "Waiting for symbol"}</strong>
          <p>
            {selectedCatalogSymbol
              ? `${formatCompactNumber(Number(selectedCatalogSymbol.liquidity.median_daily_quote_volume))} EUR median daily volume · ${selectedCatalogSymbol.liquidity.current_spread_bps} bps spread snapshot.`
              : "Select a symbol to inspect its stored production history."}
          </p>
        </div>
        <div>
          <span>Why this helps</span>
          <strong>Bounds should be intentional</strong>
          <p>Use the center and percentage offsets to see whether your lower and upper bounds are narrow, balanced, or far away before running the backtest.</p>
        </div>
      </div>

    </section>
  );
}

function Navigation({ workspace, researchView, operationsView }: { workspace: Workspace; researchView: ResearchView; operationsView: OperationsView }) {
  const links: Array<[string, ResearchView]> = [["Projects", "projects"], ["Experiments", "experiments"], ["Grid Lab", "grid-lab"], ["Runs", "runs"], ["Compare", "compare"], ["Data", "data"], ["Research jobs", "research-jobs"], ["Evidence & audit", "evidence-audit"], ["Candidate selection", "candidate-selection"]];
  const operationsLinks: Array<[string, OperationsView]> = [["Command Center", "command-center"], ["Qualification", "qualification"], ["Reconciliation", "reconciliation"], ["Incidents", "incidents"], ["Evidence & Audit", "evidence-audit"]];
  return (
    <nav aria-label="Studio" className="nav-groups">
      <section aria-labelledby="research-nav">
        <h2 id="research-nav">Research</h2>
        {links.map(([item, view]) => (
          <a
            className={workspace === "research" && researchView === view ? "active" : ""}
            aria-current={workspace === "research" && researchView === view ? "page" : undefined}
            href={`#/research/${view}`}
            key={item}
          >
            {item}
          </a>
        ))}
      </section>
      <section aria-labelledby="operations-nav">
        <h2 id="operations-nav">Operations</h2>
        {operationsLinks.map(([item, view]) => (
          <a
            className={workspace === "operations" && operationsView === view ? "active" : ""}
            aria-current={workspace === "operations" && operationsView === view ? "page" : undefined}
            href={`#/operations/${view}`}
            key={item}
          >
            {item}
          </a>
        ))}
      </section>
      <a className="legacy-link" href="/">Open legacy Studio</a>
    </nav>
  );
}

function evidenceRecord(value: unknown): Record<string, unknown> {
  return value !== null && typeof value === "object" && !Array.isArray(value)
    ? value as Record<string, unknown>
    : {};
}

function evidenceStringArray(value: unknown): string[] {
  return Array.isArray(value) ? value.map(String) : [];
}

function evidenceText(value: unknown, fallback = "—"): string {
  return value === undefined || value === null ? fallback : String(value);
}

function evidenceArray(value: unknown): Record<string, unknown>[] {
  return Array.isArray(value) ? value.map(evidenceRecord) : [];
}

/**
 * Reports whether a backend evidence artifact is fully computed, partially
 * computed, or a placeholder. Artifacts declare this themselves via
 * `provenance.computed` and `provenance.unverified_sections`; the Studio never
 * infers it and never upgrades an artifact that stays silent.
 */
function EvidenceProvenanceWarning({ artifact }: { artifact?: EvidenceArtifact }) {
  const record = evidenceRecord(artifact);
  if (Object.keys(record).length === 0) return null;
  const provenance = evidenceRecord(record.provenance);
  if (provenance.computed === true) return null;

  // A missing provenance block is unknown, and unknown is never treated as safe.
  const declared = Object.keys(provenance).length > 0;
  const sections = Array.isArray(provenance.unverified_sections)
    ? provenance.unverified_sections.map(String)
    : Array.isArray(provenance.unverified_claims)
      ? provenance.unverified_claims.map(String)
      : [];
  const computedSections = Array.isArray(provenance.computed_sections)
    ? provenance.computed_sections.map(String)
    : [];
  const partial = computedSections.length > 0 && sections.length > 0;
  const fallbackHeadline = !declared
    ? "Evidence does not declare how it was produced — treat it as unverified"
    : partial
      ? "Partially computed evidence — some sections are not measurements"
      : "Placeholder evidence — not computed from a backtest";

  return (
    <div className="evidence-placeholder" role="alert">
      <strong>{evidenceText(provenance.headline, fallbackHeadline)}</strong>
      <p>{evidenceText(provenance.detail)}</p>
      {computedSections.length > 0 && (
        <p className="evidence-placeholder-claims">
          Computed sections: {computedSections.join(", ")}
        </p>
      )}
      {sections.length > 0 && (
        <p className="evidence-placeholder-claims">
          Unverified sections: {sections.join(", ")}
        </p>
      )}
      {provenance.tracking_ticket !== undefined && provenance.tracking_ticket !== null && (
        <p className="evidence-placeholder-claims">
          Tracked by Ticket {evidenceText(provenance.tracking_ticket)}.
        </p>
      )}
    </div>
  );
}

/**
 * Enforces FE-6: any panel rendering evidence with a `provenance` field must
 * wrap its content in `EvidenceSection` so the computed/incomplete warning is
 * never left out by an individual call site remembering (or forgetting) to
 * import `EvidenceProvenanceWarning` directly. New evidence panels should use
 * this wrapper instead of rendering `EvidenceProvenanceWarning` standalone.
 */
function EvidenceSection({
  artifact,
  children,
}: {
  artifact?: EvidenceArtifact;
  children: ReactNode;
}) {
  return (
    <>
      <EvidenceProvenanceWarning artifact={artifact} />
      {children}
    </>
  );
}

function EvidenceAuditView({
  research,
  configuration,
  draft,
  mode,
  selectedDataset,
  selectedRange,
  walkForward,
  panelRobustness,
  panelRobustnessJob,
  onWalkForward,
  onPanelRobustness,
  onPanelRobustnessJob,
  onCancelPanelRobustness,
}: {
  research: ResearchPort;
  configuration?: StudioConfiguration;
  draft?: Draft;
  mode: ResearchMode;
  selectedDataset?: FrozenProductionPanel["datasets"][number];
  selectedRange?: FrozenProductionPanel["datasets"][number]["verified_ranges"][number];
  walkForward?: EvidenceArtifact;
  panelRobustness?: EvidenceArtifact;
  panelRobustnessJob?: PanelRobustnessJob;
  onWalkForward(value: EvidenceArtifact): void;
  onPanelRobustness(value: EvidenceArtifact): void;
  onPanelRobustnessJob(value?: PanelRobustnessJob): void;
  onCancelPanelRobustness(jobId: string): void;
}) {
  const [busy, setBusy] = useState<"walk-forward" | "panel" | undefined>();
  const [error, setError] = useState<string>();

  const base = configuration?.default_spec;
  const directEvidenceReady = base?.data?.kind === "dataframe" && (base.data.records?.length ?? 0) > 0;
  const productionEvidenceReady = mode === "production" && !!selectedDataset && !!selectedRange;
  const useProductionPanelJob = productionEvidenceReady && !directEvidenceReady;
  const evidenceReady = directEvidenceReady || productionEvidenceReady;
  const runWalkForward = async () => {
    if (!base) return;
    setBusy("walk-forward"); setError(undefined);
    try {
      onWalkForward(await research.runWalkForwardEvidence({
        // Ticket 16 evidence is defined on the common 250 USDT validation allocation, so the
        // request states it explicitly rather than inheriting an unrelated preset's cash.
        base: { ...base, symbol: draft?.symbol ?? base.symbol, initial_cash: COMMON_ALLOCATION_USDT },
        space: {
          "grid.levels": Array.from(
            new Set([
              Math.max(4, (draft?.levels ?? 12) - 4),
              draft?.levels ?? 12,
              Math.min(32, (draft?.levels ?? 12) + 4),
            ]),
          ),
        },
        objective: "deflated_sharpe",
      }));
    } catch (reason) {
      setError(reason instanceof Error ? reason.message : "Ticket 16 evidence failed");
    } finally { setBusy(undefined); }
  };
  const runPanel = async () => {
    if (!base) return;
    setBusy("panel"); setError(undefined);
    try {
      if (useProductionPanelJob && research.createPanelRobustnessJob && selectedDataset && selectedRange) {
        const created = await research.createPanelRobustnessJob({
          base: { ...base, symbol: selectedDataset.symbol },
          dataset_id: selectedDataset.dataset_id,
          start: selectedRange.start,
          end: selectedRange.end,
          analysis_interval: "1d",
        });
        onPanelRobustnessJob(created);
        if (created.result) onPanelRobustness(created.result);
        window.history.replaceState(null, "", panelRobustnessJobRoute(created.id));
      } else {
        if (!walkForward) return;
        onPanelRobustness(await research.runPanelRobustnessEvidence({
          base: { ...base, symbol: draft?.symbol ?? base.symbol },
        }));
      }
    } catch (reason) {
      setError(reason instanceof Error ? reason.message : "Ticket 17 evidence failed");
    } finally { setBusy(undefined); }
  };

  const walkSummary = evidenceRecord(evidenceRecord(walkForward).summary);
  const walkSelection = evidenceRecord(evidenceRecord(walkForward).selection);
  const walkMethodology = evidenceRecord(evidenceRecord(walkForward).methodology);
  const walkIndependent = evidenceRecord(walkMethodology.independent_oos_evidence);
  const robustness = evidenceRecord(panelRobustness);
  const panel = evidenceRecord(robustness.panel);
  const panelMethodology = evidenceRecord(robustness.methodology);
  const panelIndependent = evidenceRecord(panelMethodology.independent_oos_evidence);
  const panelFrozenExposure = evidenceRecord(
    evidenceRecord(panelMethodology.frozen_candidate_exposure)[String(panel.proposed_symbol ?? "")],
  );
  const regimes = evidenceRecord(robustness.regimes);
  const adaptation = evidenceRecord(robustness.adaptation);
  const stress = evidenceRecord(robustness.stress);
  const economics = evidenceRecord(robustness.economics);
  const cells = evidenceArray(regimes.cells);
  const stresses = evidenceArray(stress.settings);
  const states = evidenceArray(adaptation.states).map(
    (state) => `${evidenceText(state.state)}${state.covered ? "" : " (not observed)"}`,
  );

  return (
    <section className="evidence-audit">
      {error && <p className="error" role="alert">{error}</p>}
      <section className="focus-card" aria-labelledby="walk-forward-evidence-heading">
        <div className="result-heading"><div><p className="eyebrow">Ticket 16 · chronological development</p><h2 id="walk-forward-evidence-heading">Walk-forward evidence</h2><p>Rolling primary evidence is kept separate from expanding sensitivity.</p></div><button type="button" disabled={!directEvidenceReady || busy !== undefined} onClick={() => void runWalkForward()}>{busy === "walk-forward" ? "Running…" : "Run Ticket 16 evidence"}</button></div>
        {!directEvidenceReady && <p className="note">Ticket 16 is unavailable for the current synthetic sandbox. Select or import a calendar-backed evidence dataset before running the 24-month / 8-fold policy; the backend will continue to reject incomplete calendars.</p>}
        <div className="summary-grid"><article><span>Policy</span><strong>8 chronological folds</strong></article><article><span>Window</span><strong>24 months → 3 months</strong></article><article><span>Allocation</span><strong>250 common denominator</strong></article><article><span>Random CV</span><strong>DISALLOWED</strong></article></div>
        {walkForward && <>
          <div className="gate-strip"><article className="gate gate-pass"><strong>{evidenceText(walkSummary.fold_count, "8")}</strong><span>Folds completed</span><p>Exact fold identities are preserved in the artifact.</p></article><article className="gate gate-pass"><strong>{evidenceText(walkSummary.linked_annualized_return)}</strong><span>Linked annualized return</span><p>Flow-adjusted result from the backend report.</p></article></div>
          <div className="production-provenance"><div><strong>Fold-local selection</strong><span>{evidenceText(evidenceRecord(walkMethodology.classifications).genuine_fold_local_parameter_selection, "classification unavailable")}</span></div><div><strong>Independent out-of-sample evidence</strong><span>{evidenceText(walkIndependent.classification, "classification unavailable")} · {evidenceText(walkIndependent.reason, "Backend reason unavailable")}</span></div><div><strong>Frozen candidate exposure</strong><span>{evidenceText(evidenceRecord(walkMethodology.frozen_candidate_exposure).direct_interval_overlap_count, "—")} direct overlaps · {evidenceText(evidenceRecord(walkMethodology.frozen_candidate_exposure).retrospective_selection_exposure_count, "—")} retrospective exposures</span></div></div>
          <div className="production-provenance"><div><strong>Primary path</strong><span>{evidenceText(walkSelection.primary_path, "rolling_primary")}</span></div><div><strong>Expanding sensitivity</strong><span>{walkSelection.expanding_influences_primary === false ? "Expanding sensitivity does not select the primary path" : "Influence status unavailable"}</span></div><div><strong>Artifact identity</strong><code>{evidenceText(evidenceRecord(walkForward).identity && evidenceRecord(evidenceRecord(walkForward).identity).artifact_id)}</code></div></div>
          <details><summary>Show fold evidence</summary><div className="production-provenance">{evidenceArray(walkForward.folds).map((fold) => { const training = evidenceRecord(fold.training); const test = evidenceRecord(fold.test); const results = evidenceRecord(fold.results); return <div key={evidenceText(fold.fold)}><strong>Fold {evidenceText(fold.fold)}</strong><span>{evidenceText(training.start)} → {evidenceText(test.end_exclusive)} · return {evidenceText(results.flow_adjusted_return)} · cycles {evidenceText(results.completed_cycles)}</span></div>; })}</div></details>
        </>}
      </section>
      <section className="focus-card" aria-labelledby="panel-robustness-heading">
        <div className="result-heading"><div><p className="eyebrow">Ticket 17 · cross-symbol and adverse execution</p><h2 id="panel-robustness-heading">Panel & regime robustness</h2><p>{useProductionPanelJob ? "Production replay uses a durable backend job over the selected verified range and backend-owned panel resolution." : "Ticket 17 requires a selected Ticket 16 artifact before it can run."}</p></div><button type="button" disabled={(!useProductionPanelJob && !walkForward) || !evidenceReady || busy !== undefined} onClick={() => void runPanel()}>{busy === "panel" ? "Running…" : "Run Ticket 17 robustness"}</button></div>
        {!panelRobustness && <p className="note">{useProductionPanelJob ? "The backend will resolve the frozen production panel from the selected verified replay range and run Ticket 17 as a durable job." : "Run Ticket 16 first. No panel gate can be evaluated independently of the chronological development artifact."}</p>}
        {panelRobustnessJob && <section className="focus-card"><div className="result-heading"><div><p className="eyebrow">Durable Ticket 17 job</p><h3>{panelRobustnessJob.status} · {panelRobustnessJob.phase}</h3><p>{selectedDataset?.symbol ?? draft?.symbol ?? "Selected symbol"} · {panelRobustnessJob.progress}% · {panelRobustnessJob.elapsed_seconds}s elapsed</p></div>{activePanelRobustnessJob(panelRobustnessJob) && <button type="button" title="Cancellation takes effect at the next phase checkpoint, not instantly — any in-flight sub-run finishes first." onClick={() => onCancelPanelRobustness(panelRobustnessJob.id)}>Cancel job</button>}</div>{panelRobustnessJob.error && <p className="error" role="alert">{panelRobustnessJob.error}</p>}{panelRobustnessJob.cache_hit && <p className="note">Cached computed artifact reused from job {panelRobustnessJob.cached_from_job_id}.</p>}</section>}
        {panelRobustness && <EvidenceSection artifact={panelRobustness}>
          <div className="summary-grid"><article><span>Panel</span><strong>{evidenceText(panel.symbols && Array.isArray(panel.symbols) ? panel.symbols.length : 0)} symbols</strong></article><article><span>Proposed symbol</span><strong>{evidenceText(panel.proposed_symbol)}</strong></article><article><span>Regime cells</span><strong>Nine analytical regime cells</strong></article><article><span>Adaptation</span><strong>Five trading adaptation states</strong></article></div>
          <div className="production-provenance"><div><strong>Fold-local selection</strong><span>{evidenceText(evidenceRecord(panelMethodology.classifications).genuine_fold_local_parameter_selection, "classification unavailable")}</span></div><div><strong>Independent out-of-sample evidence</strong><span>{evidenceText(panelIndependent.classification, "classification unavailable")} · {evidenceText(panelIndependent.reason, "Backend reason unavailable")}</span></div><div><strong>Development Search</strong><span>{evidenceText(evidenceRecord(panelMethodology.development_search).family_identity, "not bound")}</span></div><div><strong>Frozen candidate exposure</strong><span>{evidenceText(panelFrozenExposure.direct_interval_overlap_count, "—")} direct overlaps · {evidenceText(panelFrozenExposure.retrospective_selection_exposure_count, "—")} retrospective exposures</span></div></div>
          <div className="production-provenance"><div><strong>Breadth gate</strong><span>{evidenceText(evidenceRecord(panel.breadth_rule).symbols_passing)} / {evidenceText(evidenceRecord(panel.breadth_rule).required_symbols)} symbols · {evidenceRecord(panel.breadth_rule).passed ? "PASSED" : "FAILED"}</span></div><div><strong>Regime/adaptation boundary</strong><span>{regimes.analytical_cells_separate_from_adaptation_states ? "Analytical cells remain separate from trading adaptation states" : "Boundary unavailable"}</span></div><div><strong>Adaptation coverage</strong><span>{states.join(" · ")}</span></div></div>
          <details><summary>Show nine regime cells</summary><div className="production-provenance">{cells.map((cell) => <div key={evidenceText(cell.cell)}><strong>{evidenceText(cell.cell)}</strong><span>{cell.status === "VERIFIED" ? <>flow-adjusted return {evidenceText(cell.flow_adjusted_return)} · {evidenceText(cell.calendar_months)} month(s) · drawdown {evidenceText(evidenceRecord(cell.risk).max_drawdown)}</> : <>not observed · {evidenceText(cell.reason)}</>}</span></div>)}</div><p className="note">{regimes.coverage_complete ? "Every analytical cell was observed in the declared calendar." : evidenceText(regimes.coverage_note)}</p></details>
          <details><summary>Show adverse execution settings</summary><div className="production-provenance">{stresses.map((item) => <div key={evidenceText(item.name)}><strong>{evidenceText(item.name)}</strong><span>{evidenceText(evidenceRecord(item.assumption).description)} · result {evidenceText(item.result)} vs baseline {evidenceText(item.baseline_result)} · {item.within_risk === false ? "FAILED RISK" : "within risk"}{item.changed_execution_path === false ? " · SETTING DID NOT BIND" : ""}</span></div>)}</div><p><strong>{evidenceRecord(stress.combined).positive && evidenceRecord(stress.combined).terminal_stop === false ? "Combined stress remains positive · no terminal stop" : "Combined stress gate failed"}</strong></p></details>
          <div className="summary-grid"><article><span>Flow-adjusted total result</span><strong>{evidenceText(evidenceRecord(economics.flow_adjusted_total_result).value)}</strong></article><article><span>Realized paired-cycle evidence</span><strong>{evidenceText(evidenceRecord(economics.positive_realized_paired_cycle_evidence).value)}</strong></article><article><span>Buy-and-hold base appreciation</span><strong>{evidenceText(evidenceRecord(economics.buy_and_hold_base_appreciation).value)}</strong></article></div>
          <p className="note">Buy-and-hold base appreciation is reported beside, never inside, realized grid economics: a net-long grid inherits that exposure and it is not attributable to the strategy.</p>
        </EvidenceSection>}
      </section>
    </section>
  );
}

function CandidateSelectionView({
  research,
  configuration,
  draft,
  ticket16Artifact,
  ticket17Artifact,
  datasetIdentities,
}: {
  research: ResearchPort;
  configuration?: StudioConfiguration;
  draft?: Draft;
  ticket16Artifact?: EvidenceArtifact;
  ticket17Artifact?: EvidenceArtifact;
  datasetIdentities: string[];
}) {
  const [artifact, setArtifact] = useState<Record<string, unknown>>();
  const [error, setError] = useState<string>();
  const base = configuration?.default_spec;
  const run = async () => {
    if (!base || !research.runCandidateSelection || !ticket16Artifact || !ticket17Artifact) return;
    setError(undefined);
    try {
      setArtifact(await research.runCandidateSelection({
        base: { ...base, symbol: draft?.symbol ?? base.symbol },
        search_space: { "grid.levels": [draft?.levels ?? 12], "sizing.value": [draft?.quoteSize ?? 80] },
        seed: 18018, trial_budget: 32,
        ticket16_artifact: ticket16Artifact,
        ticket17_artifact: ticket17Artifact,
        dataset_identities: datasetIdentities,
        fixed_assumptions: { development_only: true },
      }));
    } catch (reason) { setError(reason instanceof Error ? reason.message : "Candidate selection failed"); }
  };
  const value = (key: string, fallback = "—") => artifact?.[key] == null ? fallback : String(artifact[key]);
  const trials = evidenceArray(artifact?.trials);
  const upstream = evidenceRecord(artifact?.upstream);
  const dsr = evidenceRecord(artifact?.dsr);
  const ticket16Methodology = evidenceRecord(evidenceRecord(ticket16Artifact).methodology);
  const ticket16Independent = evidenceRecord(ticket16Methodology.independent_oos_evidence);
  const ticket17Methodology = evidenceRecord(evidenceRecord(ticket17Artifact).methodology);
  const ticket17Independent = evidenceRecord(ticket17Methodology.independent_oos_evidence);
  const candidateMethodology = evidenceRecord(artifact?.methodology);
  const candidateIndependent = evidenceRecord(candidateMethodology.independent_oos_evidence);
  const dimensions = Array.isArray(artifact?.searchable_parameters) ? artifact.searchable_parameters.map(String).join(" · ") : "—";
  return <section className="candidate-selection">
    {error && <p className="error" role="alert">{error}</p>}
    <section className="focus-card"><div className="result-heading"><div><h2>Ticket 20 handoff status</h2><p>Results are visibly development-only, non-holdout, and non-promotion evidence.</p></div><button type="button" disabled={!base || !research.runCandidateSelection || !ticket16Artifact || !ticket17Artifact} onClick={() => void run()}>Run bounded search</button></div>
      {(!ticket16Artifact || !ticket17Artifact) && <p className="note">Run and review Ticket 16 and Ticket 17 in Evidence &amp; audit before candidate selection. The browser will pass those exact backend artifacts into the bounded search.</p>}
      <EvidenceSection artifact={ticket17Artifact}>
        <div className="summary-grid"><article><span>Status</span><strong>{value("status", "NOT RUN")}</strong></article><article><span>Seed / budget</span><strong>{artifact ? `${value("seed")} / ${value("trial_budget")}` : "—"}</strong></article><article><span>Trial family</span><strong><code>{value("trial_family_identity")}</code></strong></article><article><span>Ticket 20 eligible</span><strong>{artifact?.ticket20_handoff_eligible ? "YES" : "NO"}</strong></article></div>
      </EvidenceSection>
    </section>
    <section className="focus-card" aria-labelledby="backend-methodology-heading"><h2 id="backend-methodology-heading">Backend evidence methodology</h2><p>The classifications and reasons below come from the sealed backend evidence.</p><div className="production-provenance"><div><strong>Ticket 16 classification</strong><span>{evidenceText(ticket16Independent.classification, "classification unavailable")}</span><p>{evidenceText(ticket16Independent.reason, "Backend reason unavailable")}</p></div><div><strong>Ticket 17 classification</strong><span>{evidenceText(ticket17Independent.classification, "classification unavailable")}</span><p>{evidenceText(ticket17Independent.reason, "Backend reason unavailable")}</p></div>{artifact && <div><strong>Candidate handoff classification</strong><span>{evidenceText(candidateIndependent.classification, "classification unavailable")}</span><p>{evidenceText(candidateIndependent.reason, "Backend reason unavailable")}</p></div>}</div></section>
    <section className="focus-card"><h2>Backend-owned evidence and search dimensions</h2><div className="summary-grid"><article><span>Ticket 16 upstream</span><strong><code>{String(upstream?.ticket16_artifact_id ?? "—")}</code></strong></article><article><span>Ticket 17 upstream</span><strong><code>{String(upstream?.ticket17_artifact_id ?? "—")}</code></strong></article><article><span>DSR confidence</span><strong>{String(dsr?.threshold ?? "0.95 threshold")}</strong></article><article><span>Dimensions</span><strong>{dimensions}</strong></article></div><p>Fixed assumptions, gates, DSR, ranking, and rejection reasons are calculated by the backend. The browser cannot change thresholds, search space, or finalist selection.</p>{artifact && <details><summary>Show trial outcomes ({trials.length})</summary><div className="production-provenance">{trials.map((trial) => <div key={String(trial.ordinal)}><strong>{String(trial.outcome)}</strong><span>{JSON.stringify(trial.parameters)} · {evidenceStringArray(trial.failure_reasons).join(", ") || "no failure"}</span></div>)}</div></details>}</section>
    {artifact && <section className="focus-card" aria-labelledby="candidate-handoff-heading">
      <div className="result-heading">
        <div>
          <p className="eyebrow">Ticket 20 · sealed holdout handoff</p>
          <h2 id="candidate-handoff-heading">Review the package boundary</h2>
          <p>The selected candidate can enter holdout preparation only when the backend reports it eligible. Holdout results remain indivisible and backend-owned.</p>
        </div>
        <span className="scope">{artifact.ticket20_handoff_eligible ? "READY TO PREPARE" : "BLOCKED"}</span>
      </div>
      <ol className="workflow-steps" aria-label="Paper candidate package lifecycle">
        <li><strong>Prepare</strong><span>Freeze the candidate, code, schemas, datasets, costs, rules, models, thresholds, and seeds.</span></li>
        <li><strong>Seal</strong><span>Complete minute and event holdout paths, all gates, parity checks, hashes, and replay fingerprints as one bundle.</span></li>
        <li><strong>Transfer</strong><span>Move the exact sealed package with a durable receipt; research evidence is no longer editable.</span></li>
        <li><strong>Verify / Admit</strong><span>Operations verifies hashes and zero unresolved gates. Admission does not start qualification.</span></li>
      </ol>
      <p className="note"><strong>No automatic Paper start:</strong> reviewing, sealing, transferring, or admitting a package cannot activate an online runtime. Starting Paper is a later, distinct Operations action.</p>
    </section>}
  </section>;
}

function ResearchViewPanel({
  view,
  run,
  research,
  configuration,
  draft,
  researchJobs,
  researchJobBusy,
  onStartResearch,
  onCancelResearch,
  archiveJobs,
  onStartArchive,
  onSelectDatasetForExperiments,
  walkForwardEvidence,
  panelRobustnessEvidence,
  mode,
  selectedDataset,
  selectedRange,
  panelRobustnessJob,
  onWalkForwardEvidence,
  onPanelRobustnessEvidence,
  onPanelRobustnessJob,
  onCancelPanelRobustness,
  datasetIdentities,
}: {
  view: Exclude<ResearchView, "experiments" | "projects">;
  run?: StudioBacktestRun;
  research: ResearchPort;
  configuration?: StudioConfiguration;
  draft?: Draft;
  researchJobs: ResearchJob[];
  researchJobBusy: boolean;
  onStartResearch(): void;
  onCancelResearch(jobId: string): void;
  archiveJobs: ArchiveSyncJob[];
  onStartArchive(symbol?: string): void;
  onSelectDatasetForExperiments(symbol: string, preferredVerifiedRangeKey?: string): void;
  walkForwardEvidence?: EvidenceArtifact;
  panelRobustnessEvidence?: EvidenceArtifact;
  mode: ResearchMode;
  selectedDataset?: FrozenProductionPanel["datasets"][number];
  selectedRange?: FrozenProductionPanel["datasets"][number]["verified_ranges"][number];
  panelRobustnessJob?: PanelRobustnessJob;
  onWalkForwardEvidence(value: EvidenceArtifact): void;
  onPanelRobustnessEvidence(value: EvidenceArtifact): void;
  onPanelRobustnessJob(value?: PanelRobustnessJob): void;
  onCancelPanelRobustness(jobId: string): void;
  datasetIdentities: string[];
}) {
  const researchRecordDescription = "Move through the research record without mixing setup controls, result interpretation, and long-running jobs.";
  const viewIdentity: Record<Exclude<ResearchView, "experiments" | "projects">, { title: string; description: string; authority?: string }> = {
    "grid-lab": {
      title: "Grid Lab",
      description: "Dataset selection and regime-aware configuration shell. The browser previews the payload; Run backtest submits a real backend-executed historical replay job and returns backend-owned evidence.",
      authority: "BROWSER PREVIEW + BACKEND BACKTEST",
    },
    runs: { title: "Runs", description: researchRecordDescription },
    compare: { title: "Compare experiments", description: researchRecordDescription },
    data: { title: "Verified market data", description: researchRecordDescription },
    "research-jobs": { title: "Research jobs", description: researchRecordDescription },
    "evidence-audit": {
      title: "Evidence & audit",
      description: "Backend-owned Ticket 16 and Ticket 17 evidence. The Studio presents results and never recalculates or overrides gates.",
      authority: "NO PROMOTION AUTHORITY",
    },
    "candidate-selection": {
      title: "Candidate selection",
      description: "Bounded deterministic development search. The backend owns DSR, gates, ranking, and exact rejection reasons.",
      authority: "READ-ONLY · NO PROMOTION AUTHORITY",
    },
  };
  const identity = viewIdentity[view];
  return (
    <main className="workspace">
      {identity.authority
        ? <div className="page-title"><div><p className="eyebrow">Research · {identity.title}</p><h1>{identity.title}</h1><p>{identity.description}</p></div><div className="page-title-actions"><span className="scope">{identity.authority}</span><a className="scope" href="#/research/experiments">Back to experiments</a></div></div>
        : <div className="page-title"><div><p className="eyebrow">Research · {identity.title}</p><h1>{identity.title}</h1><p>{identity.description}</p></div><a className="scope" href="#/research/experiments">Back to experiments</a></div>}
      {view === "runs" && <RunsWorkspace research={research} latestRun={run} />}
      {view === "grid-lab" && <GridLabPanel research={research} />}
      {view === "compare" && <section className="focus-card"><h2>Compare completed experiments</h2><p>Comparison belongs after individual runs are complete. Select two or more sealed run records here when they are available.</p><div className="summary-grid"><article><span>Runs available</span><strong>{run ? 1 : 0}</strong></article><article><span>Comparison status</span><strong>{run ? "Needs another run" : "No runs yet"}</strong></article></div></section>}
      {view === "data" && <DatasetAnalysisPanel research={research} archiveJobs={archiveJobs} onStartArchive={onStartArchive} onSelectDatasetForExperiments={onSelectDatasetForExperiments} />}
      {view === "research-jobs" && <section className="production-data"><h2>Adaptive research jobs</h2><p>Long-running adaptive research is separate from one-off experiments. Reconnect to a job identity and sealed evidence here.</p>{archiveJobs.length > 0 && <div className="archive-job-list"><h3>Archive synchronization</h3>{archiveJobs.map((job) => <ArchiveSyncJobCard key={job.id} job={job} />)}</div>}<button type="button" disabled={researchJobBusy} onClick={onStartResearch}>{researchJobBusy ? "Research running…" : "Start adaptive research job"}</button>{researchJobs.length === 0 ? <p>No research jobs have been started.</p> : researchJobs.map((job) => <ResearchJobCard key={job.id} job={job} onCancel={() => onCancelResearch(job.id)} />)}</section>}
      {view === "evidence-audit" && <EvidenceAuditView research={research} configuration={configuration} draft={draft} mode={mode} selectedDataset={selectedDataset} selectedRange={selectedRange} walkForward={walkForwardEvidence} panelRobustness={panelRobustnessEvidence} panelRobustnessJob={panelRobustnessJob} onWalkForward={onWalkForwardEvidence} onPanelRobustness={onPanelRobustnessEvidence} onPanelRobustnessJob={onPanelRobustnessJob} onCancelPanelRobustness={onCancelPanelRobustness} />}
      {view === "candidate-selection" && <CandidateSelectionView research={research} configuration={configuration} draft={draft} ticket16Artifact={walkForwardEvidence} ticket17Artifact={panelRobustnessEvidence} datasetIdentities={datasetIdentities} />}
    </main>
  );
}

function toUtcInput(value: Date): string {
  return value.toISOString().slice(0, 16);
}

function toUtcDayStart(value: Date): Date {
  return new Date(Date.UTC(value.getUTCFullYear(), value.getUTCMonth(), value.getUTCDate()));
}

function toUtcIso(value: string): string {
  return `${value}:00Z`;
}

function DatasetAnalysisPanel({ research, archiveJobs, onStartArchive, onSelectDatasetForExperiments }: { research: ResearchPort; archiveJobs: ArchiveSyncJob[]; onStartArchive(symbol?: string): void; onSelectDatasetForExperiments(symbol: string, preferredVerifiedRangeKey?: string): void }) {
  const [browser, setBrowser] = useState<DatasetBrowserResponse>();
  const [archive, setArchive] = useState<FrozenProductionPanel>();
  const [browserLoading, setBrowserLoading] = useState(true);
  const [archiveLoading, setArchiveLoading] = useState(true);
  const [browserLoadError, setBrowserLoadError] = useState<string>();
  const [archiveLoadError, setArchiveLoadError] = useState<string>();
  const [analysis, setAnalysis] = useState<DatasetAnalysisResponse>();
  const [selectedId, setSelectedId] = useState("");
  const [selectedRange, setSelectedRange] = useState(0);
  const [error, setError] = useState<string>();
  const [downloadPreview, setDownloadPreview] = useState<BinanceDatasetPreview>();
  const [downloadManifest, setDownloadManifest] = useState<DatasetManifest>();
  const [downloadBusy, setDownloadBusy] = useState(false);
  const [downloadError, setDownloadError] = useState<string>();
  const [downloadStart, setDownloadStart] = useState("");
  const [downloadEnd, setDownloadEnd] = useState("");
  const [analysisStart, setAnalysisStart] = useState("");
  const [analysisEnd, setAnalysisEnd] = useState("");
  const [maxPoints, setMaxPoints] = useState(2000);
  useEffect(() => {
    let active = true;
    setBrowserLoading(true);
    setArchiveLoading(true);
    void research.getDatasetBrowser()
      .then((nextBrowser) => {
        if (active) {
          setBrowser(nextBrowser);
          setBrowserLoadError(undefined);
        }
      })
      .catch((reason) => {
        if (active) setBrowserLoadError(reason instanceof Error ? reason.message : "Dataset inventory unavailable");
      })
      .finally(() => {
        if (active) setBrowserLoading(false);
      });
    void research.getProductionArchive()
      .then((nextArchive) => {
        if (active) {
          setArchive(nextArchive);
          setArchiveLoadError(undefined);
        }
      })
      .catch((reason) => {
        if (active) setArchiveLoadError(reason instanceof Error ? reason.message : "Archive plan unavailable");
      })
      .finally(() => {
        if (active) setArchiveLoading(false);
      });
    return () => {
      active = false;
    };
  }, [research]);
  const datasets = browser?.datasets ?? [];
  const selected = datasets.find((item) => item.dataset_id === selectedId) ?? datasets[0];
  const ranges = selected?.analysis_ranges ?? [];
  const strictReplayDetail = selected
    ? strictReplayBoundaryExplanation(selected.analysis_ranges, selected.verified_ranges)
    : null;
  useEffect(() => {
    const range = selected?.analysis_ranges[selectedRange];
    if (!range) return;
    const analysisStartValue = new Date(range.start);
    const downloadStartValue = toUtcDayStart(analysisStartValue);
    const rangeEnd = new Date(range.end);
    const downloadEndValue = new Date(Math.min(rangeEnd.getTime(), downloadStartValue.getTime() + 7 * 24 * 60 * 60 * 1000));
    setAnalysisStart(toUtcInput(analysisStartValue));
    setAnalysisEnd(toUtcInput(rangeEnd));
    setDownloadStart(toUtcInput(downloadStartValue));
    setDownloadEnd(toUtcInput(downloadEndValue));
    setDownloadPreview(undefined);
    setDownloadManifest(undefined);
    setDownloadError(undefined);
  }, [selected?.dataset_id, selectedRange]);
  useEffect(() => {
    if (!selected) return;
    const currentRange = selected.analysis_ranges[selectedRange];
    const preferredVerifiedRange = selected.verified_ranges.find((range) => currentRange && sameRange(range, currentRange));
    onSelectDatasetForExperiments(
      selected.symbol,
      preferredVerifiedRange ? rangeKey(preferredVerifiedRange) : undefined,
    );
  }, [
    onSelectDatasetForExperiments,
    selected?.analysis_ranges,
    selected?.dataset_id,
    selected?.symbol,
    selected?.verified_ranges,
    selectedRange,
  ]);
  const latestArchiveJobUpdate = archiveJobs.reduce((latest, job) => job.updated_at > latest ? job.updated_at : latest, "");
  useEffect(() => {
    if (!latestArchiveJobUpdate || !archiveJobs.some((job) => ["COMPLETED", "FAILED"].includes(job.status))) return;
    Promise.all([research.getDatasetBrowser(), research.getProductionArchive(true)]).then(([nextBrowser, nextArchive]) => {
      setBrowser(nextBrowser);
      setArchive(nextArchive);
    }).catch((reason) => setError(reason instanceof Error ? reason.message : "Archive inventory refresh failed"));
  }, [latestArchiveJobUpdate, research]);
  async function refreshInventory() {
    setBrowserLoading(true);
    setArchiveLoading(true);
    setBrowserLoadError(undefined);
    setArchiveLoadError(undefined);
    const [browserResult, archiveResult] = await Promise.allSettled([
      research.getDatasetBrowser(),
      research.getProductionArchive(true),
    ]);
    if (browserResult.status === "fulfilled") setBrowser(browserResult.value);
    else setBrowserLoadError(browserResult.reason instanceof Error ? browserResult.reason.message : "Dataset inventory unavailable");
    if (archiveResult.status === "fulfilled") setArchive(archiveResult.value);
    else setArchiveLoadError(archiveResult.reason instanceof Error ? archiveResult.reason.message : "Archive plan unavailable");
    setBrowserLoading(false);
    setArchiveLoading(false);
  }
  async function inspect() {
    if (!selected || !ranges[selectedRange] || !analysisStart || !analysisEnd) return;
    setError(undefined);
    try { setAnalysis(await research.analyzeDataset(selected.dataset_id, { start: toUtcIso(analysisStart), end: toUtcIso(analysisEnd), range_identity: ranges[selectedRange].identity, profile: "descriptive.v1", max_points: maxPoints })); }
    catch (reason) { setError(reason instanceof Error ? reason.message : "Dataset analysis unavailable"); }
  }
  async function previewDownload() {
    if (!selected || !downloadStart || !downloadEnd) return;
    const start = new Date(toUtcIso(downloadStart));
    const end = new Date(toUtcIso(downloadEnd));
    const days = Math.round((end.getTime() - start.getTime()) / (24 * 60 * 60 * 1000));
    if (Number.isNaN(start.getTime()) || Number.isNaN(end.getTime()) || start.getUTCHours() !== 0 || start.getUTCMinutes() !== 0 || end.getUTCHours() !== 0 || end.getUTCMinutes() !== 0 || days < 1 || days > 7) {
      setDownloadError("Choose whole UTC days with a range between 1 and 7 days.");
      return;
    }
    setDownloadBusy(true); setDownloadError(undefined); setDownloadManifest(undefined);
    try {
      setDownloadPreview(await research.previewProductionDataset({
        symbol: selected.symbol, interval: "1m", start: toUtcIso(downloadStart), end: toUtcIso(downloadEnd),
      }));
    } catch (reason) { setDownloadError(reason instanceof Error ? reason.message : "Production download preview unavailable"); }
    finally { setDownloadBusy(false); }
  }
  async function importDownload() {
    if (!downloadPreview) return;
    setDownloadBusy(true); setDownloadError(undefined);
    try { setDownloadManifest(await research.importProductionDataset(downloadPreview.preview_id)); }
    catch (reason) { setDownloadError(reason instanceof Error ? reason.message : "Production download failed"); }
    finally { setDownloadBusy(false); }
  }
  const series = analysis?.analysis?.series ?? [];
  const archiveHealth = browser?.status === "blocked" && browser.datasets.some((item) => item.readiness === "ready") ? "PARTIAL" : browser?.status.toUpperCase();
  const symbolStatus = browserLoading
    ? "Loading available symbols…"
    : browserLoadError
      ? "Symbol inventory unavailable"
      : datasets.length === 0
        ? "No backend symbols are available"
        : `${datasets.length} symbol${datasets.length === 1 ? "" : "s"} available`;
  const selectedArchiveJobs = archiveJobs
    .filter((job) => job.scope !== "all" && selected && job.symbol === selected.symbol)
    .sort((left, right) => right.updated_at.localeCompare(left.updated_at));
  const allSymbolArchiveJobs = archiveJobs
    .filter((job) => job.scope === "all")
    .sort((left, right) => right.updated_at.localeCompare(left.updated_at));
  const latestArchiveJob = selectedArchiveJobs[0] ?? allSymbolArchiveJobs[0];
  const previousArchiveJobs = [...selectedArchiveJobs, ...allSymbolArchiveJobs]
    .filter((job) => job.id !== latestArchiveJob?.id)
    .sort((left, right) => right.updated_at.localeCompare(left.updated_at));
  return <section className="focus-card" aria-labelledby="dataset-analysis-heading">
    <h2 id="dataset-analysis-heading">Dataset analysis workspace</h2>
    <p>Follow the data record in order: inventory → synchronize full history → validate → choose an interval → analyze. The source is always Binance spot production at 1-minute resolution; only the chart payload is downsampled.</p>
    {browser && <div className="summary-grid"><article><span>Archive health</span><strong>{archiveHealth}</strong></article><article><span>Available symbols</span><strong>{browser.datasets.length}</strong></article><article><span>Pending partitions</span><strong>{archive?.preview.pending_partitions.toLocaleString("en-US") ?? "—"}</strong></article><article><span>Full-history plan</span><strong>{archive ? formatBytes(archive.preview.estimated_download_bytes) : "—"}</strong></article></div>}
    {browser?.blocking_reasons.length ? <details className="validation-warning"><summary>Archive quarantine: {browser.blocking_reasons.length} partition(s) need repair</summary><div className="quarantine-list">{browser.blocking_reasons.map((reason) => <p key={reason}>{reason}</p>)}</div><p className="field-help">These partitions remain excluded from verified windows until their source continuity is repaired. Other verified windows remain usable.</p></details> : null}
    <div className="workflow-guide"><strong>How this page works</strong><span>1. Select any backend symbol. 2. Download its full official history. 3. Review backend validation. 4. Pick any interval inside downloaded analysis coverage. 5. Inspect the charts and evidence.</span><button type="button" disabled={browserLoading || archiveLoading} onClick={() => void refreshInventory()}>{browserLoading || archiveLoading ? "Refreshing inventory…" : "Refresh inventory"}</button></div>
    <label htmlFor="dataset-symbol">Symbol<select id="dataset-symbol" aria-describedby="dataset-symbol-status" disabled={browserLoading || datasets.length === 0} value={selected?.dataset_id ?? ""} onChange={(event) => { setSelectedId(event.currentTarget.value); setSelectedRange(0); setAnalysis(undefined); }}>{datasets.length > 0 ? datasets.map((item) => <option key={item.dataset_id} value={item.dataset_id}>{item.symbol} · {item.readiness ?? "reported"}</option>) : <option value="">{symbolStatus}</option>}</select></label>
    <p id="dataset-symbol-status" className={`inventory-status${browserLoadError ? " error" : ""}`} role="status" aria-live="polite">{symbolStatus}</p>
    {archiveLoadError && <p className="error" role="alert">{archiveLoadError}</p>}
    <label>Downloaded analysis range<select disabled={ranges.length === 0} value={selectedRange} onChange={(event) => { setSelectedRange(Number(event.currentTarget.value)); setAnalysis(undefined); }}>{ranges.map((range, index) => <option key={`${range.start}-${range.end}`} value={index}>{range.start} → {range.end}</option>)}</select></label>
    <p className="field-help">This is locally downloaded Binance history available for descriptive analysis. If Binance has missing or malformed source candles, the valid candles remain usable and the validation record below reports the exact quality findings. Strict backtests still use only gap-free verified ranges.</p>
    {selected && <div className="dataset-facts"><article><span>Official availability</span><strong>{selected.coverage.first_date} → {selected.coverage.last_date}</strong></article><article><span>Downloaded analysis coverage</span><strong>{selected.local_coverage ? `${selected.local_coverage.first_date} → ${selected.local_coverage.last_date}` : "Not downloaded"}</strong></article><article><span>Downloaded 1m candles</span><strong>{selected.total_rows.toLocaleString("en-US")}</strong></article><article><span>Admitted bytes</span><strong>{formatBytes(selected.stored_bytes)}</strong></article><article><span>Estimated download left</span><strong>{formatBytes(selected.estimated_download_bytes)}</strong></article><article><span>Estimated normalized storage left</span><strong>{formatBytes(selected.estimated_additional_storage_bytes)}</strong></article><article><span>Downloaded months</span><strong>{selected.partition_count}/{selected.partition_count + selected.pending_partition_months.length} · {selected.validation.status}</strong></article></div>}
    {strictReplayDetail && <p className="field-help">{strictReplayDetail}</p>}
    {selected && <div className="validation-panel"><div className="section-heading"><div><span className="eyebrow">Validation record</span><h3>Can this data be trusted for research?</h3></div><span className={`status-pill ${selected.validation.status}`}>{selected.validation.status}</span></div><div className="validation-grid"><article><span>Rows</span><strong>{selected.validation.rows.toLocaleString("en-US")}</strong></article><article><span>Gaps</span><strong>{selected.validation.gaps}</strong></article><article><span>Invalid excluded</span><strong>{selected.validation.invalid_records}</strong></article><article><span>Duplicates</span><strong>{selected.validation.duplicates}</strong></article><article><span>Out of order</span><strong>{selected.validation.out_of_order}</strong></article><article><span>Months left</span><strong>{selected.pending_partition_months.length}</strong></article></div><ul className="check-list">{selected.validation.checks.map((check) => <li key={check}>{check}</li>)}</ul>{selected.quality_findings.length > 0 && <details className="quality-findings"><summary>Show {selected.quality_findings.length} source-quality finding(s)</summary><ul>{selected.quality_findings.map((finding) => <li key={finding}>{finding}</li>)}</ul></details>}</div>}
    {selected && <details className="download-panel">
      <summary>Show archive handoff evidence</summary>
      <div className="production-provenance">
        <span>Archive identity</span>
        <code>{selected.archive_id}</code>
        <span>Dataset identity</span>
        <code>{selected.dataset_id}</code>
        <span>Active partition identities</span>
        <code>{selected.partition_identities.join(", ") || "None admitted yet"}</code>
      </div>
    </details>}
    <div className="analysis-controls"><div><span className="eyebrow">Analysis interval</span><p className="field-help">Choose any start/end inside the downloaded analysis range. The backend reads all available 1-minute candles, preserves source gaps, and returns a bounded chart representation.</p></div><label>Analysis start<input type="datetime-local" min={ranges[selectedRange] ? toUtcInput(new Date(ranges[selectedRange].start)) : undefined} max={ranges[selectedRange] ? toUtcInput(new Date(ranges[selectedRange].end)) : undefined} value={analysisStart} onChange={(event) => setAnalysisStart(event.currentTarget.value)} /></label><label>Analysis end<input type="datetime-local" min={ranges[selectedRange] ? toUtcInput(new Date(ranges[selectedRange].start)) : undefined} max={ranges[selectedRange] ? toUtcInput(new Date(ranges[selectedRange].end)) : undefined} value={analysisEnd} onChange={(event) => setAnalysisEnd(event.currentTarget.value)} /></label><label>Chart points<select value={maxPoints} onChange={(event) => setMaxPoints(Number(event.currentTarget.value))}><option value="500">500</option><option value="1000">1,000</option><option value="2000">2,000</option></select></label></div>
    <button type="button" disabled={!ranges[selectedRange] || selected?.readiness === "blocked" || !analysisStart || !analysisEnd} onClick={() => void inspect()}>Inspect and analyze interval</button>
    {error && <p className="error" role="alert">{error}</p>}
    <div className="download-panel full-history-panel">
      <div className="section-heading"><div><span className="eyebrow">Selected-symbol history</span><h3>Download all available 1-minute history</h3><p>Choose a symbol above, then download every available official Binance month for that symbol. Already downloaded months are reused.</p></div><span className="scope">{selected?.pending_partition_months.length ?? "—"} months left for selected symbol</span></div>
      {selected && archive?.preview.symbols.find((item) => item.symbol === selected.symbol) && <p className="acquisition-plan"><strong>{selected.symbol}</strong> · official {archive.preview.symbols.find((item) => item.symbol === selected.symbol)?.first_available_date} → {archive.preview.symbols.find((item) => item.symbol === selected.symbol)?.last_available_date} · downloaded {selected.partition_count}/{selected.partition_count + selected.pending_partition_months.length} months · {formatBytes(selected.estimated_download_bytes)} remaining download estimate · {formatBytes(selected.estimated_additional_storage_bytes)} additional normalized storage estimate</p>}
      <div className="action-row"><button className="primary-cta" type="button" disabled={!selected || selected.pending_partition_months.length === 0 || archiveJobs.some((job) => ["QUEUED", "RUNNING"].includes(job.status) && (job.scope === "all" || job.symbol === selected.symbol))} onClick={() => onStartArchive(selected?.symbol)}>{selected ? selected.pending_partition_months.length === 0 ? `All available ${selected.symbol} history is downloaded` : `Download all available history for ${selected.symbol}` : "Select a symbol first"}</button><button type="button" disabled={!archive || archive.preview.pending_partitions === 0 || archiveJobs.some((job) => ["QUEUED", "RUNNING"].includes(job.status))} onClick={() => onStartArchive()}>{archiveJobs.some((job) => ["QUEUED", "RUNNING"].includes(job.status) && job.scope === "all") ? "All-symbol download running…" : "Download all symbols instead"}</button></div>
      {latestArchiveJob && <ArchiveSyncJobCard job={latestArchiveJob} />}
      {previousArchiveJobs.length > 0 && <details className="archive-job-history">
        <summary>Previous attempts ({previousArchiveJobs.length})</summary>
        <div className="archive-job-list">
          {previousArchiveJobs.map((job) => <ArchiveSyncJobCard key={job.id} job={job} />)}
        </div>
      </details>}
      <p className="field-help">Downloaded data is immediately available above under “Downloaded analysis range.” Choose an interval and click “Inspect and analyze interval.” Files are stored as checksum-verified Parquet under <code>GRIDLAB_STUDIO_PRODUCTION_ARCHIVE</code> (default: <code>gridlab-studio/.studio/production-archive</code>).</p>
    </div>
    <details className="download-panel">
      <summary>Targeted acquisition / repair (optional 1–7 day request)</summary>
      <h3>Targeted acquisition / repair</h3>
      <p>Use this bounded 1–7 day flow only when you need a small targeted request. For the complete history, use “Synchronize full available history” above.</p>
      <div className="download-fields"><label>Start<input type="datetime-local" step="86400" value={downloadStart} onChange={(event) => { setDownloadStart(event.currentTarget.value); setDownloadError(undefined); }} /></label><label>End<input type="datetime-local" step="86400" value={downloadEnd} onChange={(event) => { setDownloadEnd(event.currentTarget.value); setDownloadError(undefined); }} /></label></div>
      <div className="action-row"><button type="button" disabled={!selected || !downloadStart || !downloadEnd || downloadBusy} onClick={() => void previewDownload()}>Preview production download</button><button className="primary-cta" type="button" disabled={!downloadPreview || downloadBusy} onClick={() => void importDownload()}>{downloadBusy ? "Processing…" : "Download, verify and admit"}</button></div>
      {downloadPreview && <div className="production-provenance"><div><strong>Preview identity</strong><code>{downloadPreview.preview_id}</code></div><div><strong>Sources</strong><span>{downloadPreview.sources.length} official archive object(s)</span></div><div><strong>Estimated download</strong><span>{formatBytes(downloadPreview.estimated_bytes)}</span></div></div>}
      {downloadManifest && <div className="production-provenance"><div><strong>Admitted dataset</strong><code>{downloadManifest.dataset_id}</code></div><div><strong>Manifest SHA-256</strong><code>{downloadManifest.manifest_sha256}</code></div><div><strong>History</strong><span>{downloadManifest.history_environment} production · verified</span></div></div>}
      <p className="field-help">After admission, the backend stores the immutable manifest and Parquet data under <code>GRIDLAB_STUDIO_DATASETS</code> (default: <code>gridlab-studio/.studio/datasets/&lt;dataset_id&gt;/</code>). The dataset becomes available to the Data browser and manifested backtests by its dataset identity; it is not written to the browser download folder.</p>
      {downloadError && <p className="error" role="alert">{downloadError}</p>}
    </details>
    {analysis?.analysis && <div className="analysis-result"><div className="summary-grid"><article><span>Source</span><strong>{analysis.source_interval} · {analysis.source_rows.toLocaleString("en-US")} candles</strong></article><article><span>Chart payload</span><strong>{analysis.returned_points.toLocaleString("en-US")}{analysis.downsampled ? " downsampled" : ""}</strong></article><article><span>Buy and hold</span><strong>{(analysis.analysis.buy_and_hold.total_return * 100).toFixed(2)}%</strong></article><article><span>Last close</span><strong>{analysis.analysis.statistics.close.toLocaleString("en-US", { maximumFractionDigits: 4 })}</strong></article></div><div className="production-provenance"><div><strong>Analysis status</strong><span>{analysis.status}</span></div><div><strong>Interval</strong><span>{analysis.range.start} → {analysis.range.end}</span></div><div><strong>Artifact · report</strong><code>{analysis.artifact_id ?? "—"} · {analysis.report_id ?? "—"}</code></div>{analysis.failure_reasons.map((reason) => <div key={reason}><strong>Unavailable</strong><span>{reason}</span></div>)}</div><h3>Evaluation charts</h3><DatasetMetricChart series={series} metric="close" /><DatasetMetricChart series={series} metric="volume" /><DatasetMetricChart series={series} metric="drawdown" /><DatasetMetricChart series={series} metric="rolling_volatility" /><details className="technical-details"><summary>Show descriptive statistics and analytical seams</summary><div className="production-provenance"><div><strong>Descriptive statistics</strong><span>{JSON.stringify(analysis.analysis.statistics)}</span></div><div><strong>Buy-and-hold attribution</strong><span>{JSON.stringify(analysis.analysis.buy_and_hold)}</span></div><div><strong>Available measures</strong><span>returns · drawdown · rolling volatility · high/low range</span></div><div><strong>Regime overlay seam</strong><span>Optional analytical overlays are backend-owned and currently absent.</span></div></div></details></div>}
  </section>;
}

function DatasetMetricChart({ series, metric }: { series: NonNullable<DatasetAnalysisResponse["analysis"]>["series"]; metric: "close" | "volume" | "drawdown" | "rolling_volatility" }) {
  if (series.length === 0) return <p className="field-help">No points are available for this interval.</p>;
  const values = series.map((point) => metric === "close" ? point.close : metric === "volume" ? point.volume : point[metric]);
  const minimum = Math.min(...values);
  const maximum = Math.max(...values);
  const span = Math.max(maximum - minimum, Number.EPSILON);
  const points = values.map((value, index) => {
    const x = 40 + (index / Math.max(values.length - 1, 1)) * 920;
    const y = 220 - ((value - minimum) / span) * 180;
    return `${x.toFixed(2)},${y.toFixed(2)}`;
  }).join(" ");
  const title = metric === "close" ? "Price" : metric === "volume" ? "Volume" : metric === "drawdown" ? "Drawdown" : "Rolling volatility";
  return <div className="professional-chart"><div className="chart-title"><strong>{title}</strong><span>{minimum.toLocaleString("en-US", { maximumFractionDigits: 4 })} → {maximum.toLocaleString("en-US", { maximumFractionDigits: 4 })}</span></div><svg aria-label={`Backend ${metric} chart`} className="analysis-chart" role="img" viewBox="0 0 1000 260" preserveAspectRatio="none"><line x1="40" y1="40" x2="960" y2="40" /><line x1="40" y1="130" x2="960" y2="130" /><line x1="40" y1="220" x2="960" y2="220" /><polyline points={points} fill="none" /></svg><div className="chart-caption"><span>{series[0].timestamp}</span><span>{series[series.length - 1].timestamp}</span></div></div>;
}

function AuthorityHeader({ workspace }: { workspace: Workspace }) {
  if (workspace === "operations") {
    return (
      <header className="authority operations">
        <div><strong>OPERATIONS</strong><span>NO ENVIRONMENT SELECTED</span><span>GATEWAY NOT CONFIGURED</span></div>
        <div><span>VIEW DISCONNECTED</span><strong>COMMAND AUTHORITY UNAVAILABLE</strong></div>
      </header>
    );
  }
  return (
    <header className="authority research">
      <div><strong>RESEARCH</strong><span>LOCAL</span><span>Typed Studio · FastAPI</span></div>
      <div><span>LOCAL SERVICE</span><strong>NO ONLINE TRADING AUTHORITY</strong></div>
    </header>
  );
}

type SubmittedSpecification = {
  initial_cash?: number;
  grid?: {
    lower?: number;
    upper?: number;
    levels?: number;
    spacing?: string;
  };
  sizing?: {
    value?: number;
  };
};

type ReplaySeries = {
  x?: number[];
  timestamps?: string[];
  price?: number[];
};

type ReplayTrade = {
  side?: string;
  qty?: number;
  entry_price?: number;
  exit_price?: number;
  opened_at?: string;
  closed_at?: string;
  entry_x?: number;
  exit_x?: number;
  pnl?: number;
  bars_held?: number;
  exit_reason?: string;
};

type ReplayGrid = {
  lower?: number;
  upper?: number;
  center?: number;
  levels?: number[];
  adaptive?: boolean;
};

function formatChartPrice(value: number, quoteAsset: string): string {
  const digits = value >= 1000 ? 0 : value >= 100 ? 2 : value >= 1 ? 3 : 5;
  return `${value.toFixed(digits)} ${quoteAsset}`;
}

function ReplayVisualization({ run }: { run: StudioBacktestRun }) {
  const result = run.result as { series?: ReplaySeries; trades?: ReplayTrade[]; grid?: ReplayGrid };
  const series = result.series;
  const trades = Array.isArray(result.trades) ? result.trades : [];
  const grid = result.grid;
  const quoteAsset = run.provenance?.quote_asset ?? "USDT";
  const xValues = Array.isArray(series?.x) ? series.x.filter((value) => Number.isFinite(value)) : [];
  const timestamps = Array.isArray(series?.timestamps) ? series.timestamps : [];
  const prices = Array.isArray(series?.price) ? series.price.filter((value) => Number.isFinite(value)) : [];
  const gridLevels = !grid?.adaptive && Array.isArray(grid?.levels)
    ? grid.levels.filter((value) => Number.isFinite(value))
    : [];
  if (prices.length < 2 || xValues.length !== prices.length) {
    return null;
  }

  const [expanded, setExpanded] = useState(false);
  const [tradePage, setTradePage] = useState(0);
  const dialogRef = useRef<HTMLElement>(null);
  const expandTriggerRef = useRef<HTMLButtonElement>(null);
  const minVisiblePoints = Math.min(prices.length, Math.max(2, Math.min(24, Math.ceil(prices.length * 0.5))));
  const [viewport, setViewport] = useState(() => ({
    startIndex: 0,
    endIndex: prices.length - 1,
  }));
  const dragState = useRef<{ pointerX: number; startIndex: number; endIndex: number } | null>(null);

  useEffect(() => {
    setViewport({
      startIndex: 0,
      endIndex: prices.length - 1,
    });
    setTradePage(0);
  }, [run.id, prices.length]);

  useEffect(() => {
    if (!expanded) return undefined;
    const dialog = dialogRef.current;
    const appRoot = document.getElementById("root") ?? document.querySelector(".shell")?.parentElement;
    appRoot?.setAttribute("inert", "");
    const previouslyFocused = document.activeElement instanceof HTMLElement ? document.activeElement : null;
    const focusableSelector = [
      "button:not([disabled])",
      "[href]",
      "input:not([disabled])",
      "select:not([disabled])",
      "textarea:not([disabled])",
      "[tabindex]:not([tabindex=\"-1\"])",
    ].join(",");

    const focusables = () => Array.from(dialog?.querySelectorAll<HTMLElement>(focusableSelector) ?? []);
    focusables()[0]?.focus();

    function closeOnEscape(event: KeyboardEvent) {
      if (event.key === "Escape") {
        event.preventDefault();
        setExpanded(false);
        return;
      }
      if (event.key !== "Tab") return;
      const available = focusables();
      if (available.length === 0) {
        event.preventDefault();
        dialog?.focus();
        return;
      }
      const first = available[0];
      const last = available[available.length - 1];
      if (event.shiftKey && document.activeElement === first) {
        event.preventDefault();
        last.focus();
      } else if (!event.shiftKey && document.activeElement === last) {
        event.preventDefault();
        first.focus();
      }
    }
    dialog?.addEventListener("keydown", closeOnEscape);
    return () => {
      dialog?.removeEventListener("keydown", closeOnEscape);
      appRoot?.removeAttribute("inert");
      window.setTimeout(() => {
        const restoreTarget = expandTriggerRef.current ?? previouslyFocused;
        if (restoreTarget && document.contains(restoreTarget)) restoreTarget.focus();
      }, 0);
    };
  }, [expanded]);

  const boundedViewport = useMemo(() => {
    const fullStartIndex = 0;
    const fullEndIndex = prices.length - 1;
    const requestedCount = Math.max(
      minVisiblePoints,
      Math.min(prices.length, viewport.endIndex - viewport.startIndex + 1),
    );
    let startIndex = clamp(
      Math.round(viewport.startIndex),
      fullStartIndex,
      Math.max(fullStartIndex, prices.length - requestedCount),
    );
    let endIndex = startIndex + requestedCount - 1;
    if (endIndex > fullEndIndex) {
      endIndex = fullEndIndex;
      startIndex = Math.max(fullStartIndex, endIndex - requestedCount + 1);
    }
    return { startIndex, endIndex, fullStartIndex, fullEndIndex, visibleCount: requestedCount };
  }, [minVisiblePoints, prices.length, viewport.endIndex, viewport.startIndex]);

  const visibleIndices = Array.from(
    { length: boundedViewport.endIndex - boundedViewport.startIndex + 1 },
    (_, offset) => boundedViewport.startIndex + offset,
  );
  // `series.x` contains raw candle indices, while trade entry_x/exit_x are
  // positions in this downsampled series. Plot both against the ordinal
  // downsample index so markers cannot collapse at the left edge.
  const visibleX = visibleIndices;
  const visiblePrices = visibleIndices.map((index) => prices[index]);
  const visibleTimestamps = visibleIndices.map((index) => timestamps[index]);
  const visibleXMin = visibleX[0];
  const visibleXMax = visibleX[visibleX.length - 1];
  const visibleTrades = trades.filter((trade) => {
    const entry = typeof trade.entry_x === "number" ? trade.entry_x : null;
    const exit = typeof trade.exit_x === "number" ? trade.exit_x : null;
    return (entry !== null && entry >= visibleXMin && entry <= visibleXMax)
      || (exit !== null && exit >= visibleXMin && exit <= visibleXMax);
  });
  const tradePrices = visibleTrades.flatMap((trade) => [trade.entry_price, trade.exit_price]).filter(
    (value): value is number => typeof value === "number" && Number.isFinite(value),
  );

  // Bound the number of on-chart markers so a run with thousands of trades
  // cannot mount tens of thousands of SVG nodes (which froze the browser).
  // Markers keep their 1-based position within the visible window; when the
  // window holds more than the cap, an even sample is drawn and the table
  // below still exposes every trade.
  const MAX_MARKERS = 200;
  const labeledVisibleTrades = visibleTrades.map((trade, index) => ({ trade, label: index + 1 }));
  const markerTrades = labeledVisibleTrades.length <= MAX_MARKERS
    ? labeledVisibleTrades
    : Array.from({ length: MAX_MARKERS }, (_, k) =>
        labeledVisibleTrades[Math.floor((k * labeledVisibleTrades.length) / MAX_MARKERS)]);
  const markersSampled = markerTrades.length < labeledVisibleTrades.length;

  // Page the executed-trade table instead of rendering every row at once.
  const TRADES_PER_PAGE = 100;
  const tradePageCount = Math.max(1, Math.ceil(trades.length / TRADES_PER_PAGE));
  const currentTradePage = Math.min(tradePage, tradePageCount - 1);
  const tradePageStart = currentTradePage * TRADES_PER_PAGE;
  const pagedTrades = trades.slice(tradePageStart, tradePageStart + TRADES_PER_PAGE);

  const width = 920;
  const height = expanded ? 480 : 320;
  const padding = { top: 18, right: 18, bottom: 34, left: 56 };
  const domainXMin = visibleX[0];
  const domainXMax = visibleX[visibleX.length - 1];
  const domainPrices = [...visiblePrices, ...gridLevels, ...tradePrices];
  const minPrice = Math.min(...domainPrices);
  const maxPrice = Math.max(...domainPrices);
  const paddedRange = Math.max((maxPrice - minPrice) * 0.08, maxPrice * 0.02, 0.00001);
  const domainYMin = minPrice - paddedRange;
  const domainYMax = maxPrice + paddedRange;
  const plotWidth = width - padding.left - padding.right;
  const plotHeight = height - padding.top - padding.bottom;
  const xAt = (value: number) => {
    if (domainXMax === domainXMin) return padding.left + plotWidth / 2;
    return padding.left + ((value - domainXMin) / (domainXMax - domainXMin)) * plotWidth;
  };
  const yAt = (value: number) => {
    if (domainYMax === domainYMin) return padding.top + plotHeight / 2;
    return padding.top + ((domainYMax - value) / (domainYMax - domainYMin)) * plotHeight;
  };
  const pricePath = visiblePrices.map((value, index) => `${index === 0 ? "M" : "L"} ${xAt(visibleX[index]).toFixed(2)} ${yAt(value).toFixed(2)}`).join(" ");
  const timeTicks = Array.from({ length: Math.min(6, visibleIndices.length) }, (_, tick) => {
    const localIndex = Math.round(tick * (visibleIndices.length - 1) / Math.max(1, Math.min(6, visibleIndices.length) - 1));
    return { x: visibleX[localIndex], timestamp: visibleTimestamps[localIndex] };
  });
  const canZoomIn = boundedViewport.visibleCount > minVisiblePoints;
  const canZoomOut = boundedViewport.visibleCount < prices.length;
  const centerLevel = grid?.center ?? (gridLevels.length > 0 ? gridLevels[Math.floor(gridLevels.length / 2)] : undefined);
  const nearestRung = (price: number | undefined) => {
    if (price === undefined || gridLevels.length === 0) return undefined;
    return gridLevels.reduce((nearest, level, index) => {
      if (!nearest || Math.abs(level - price) < Math.abs(nearest.level - price)) return { level, index };
      return nearest;
    }, undefined as { level: number; index: number } | undefined);
  };
  const rungRows = gridLevels.map((level, index) => {
    const entries = trades.filter((trade) => nearestRung(trade.entry_price)?.index === index).length;
    const exits = trades.filter((trade) => nearestRung(trade.exit_price)?.index === index).length;
    const side = centerLevel !== undefined && level < centerLevel ? "BUY" : "SELL";
    return { level, index, entries, exits, side };
  });

  function setViewportByCenter(nextCount: number, centerIndex: number) {
    const visibleCount = Math.max(minVisiblePoints, Math.min(prices.length, Math.round(nextCount)));
    const halfSpan = (visibleCount - 1) / 2;
    let startIndex = Math.round(centerIndex - halfSpan);
    let endIndex = startIndex + visibleCount - 1;
    if (startIndex < 0) {
      startIndex = 0;
      endIndex = visibleCount - 1;
    }
    if (endIndex > prices.length - 1) {
      endIndex = prices.length - 1;
      startIndex = Math.max(0, endIndex - visibleCount + 1);
    }
    setViewport({ startIndex, endIndex });
  }

  function zoom(factor: number) {
    const currentCount = boundedViewport.visibleCount;
    const centerIndex = boundedViewport.startIndex + (currentCount - 1) / 2;
    const nextCount = factor < 1
      ? Math.floor(currentCount * factor)
      : Math.ceil(currentCount * factor);
    setViewportByCenter(nextCount, centerIndex);
  }

  function resetViewport() {
    setViewport({
      startIndex: 0,
      endIndex: prices.length - 1,
    });
  }

  function handleWheel(event: React.WheelEvent<SVGSVGElement>) {
    event.preventDefault();
    const rect = event.currentTarget.getBoundingClientRect();
    const relative = clamp((event.clientX - rect.left - padding.left) / plotWidth, 0, 1);
    const factor = event.deltaY > 0 ? 1.25 : 0.8;
    const anchorIndex = boundedViewport.startIndex + relative * Math.max(1, boundedViewport.visibleCount - 1);
    const nextCount = factor < 1
      ? Math.floor(boundedViewport.visibleCount * factor)
      : Math.ceil(boundedViewport.visibleCount * factor);
    setViewportByCenter(nextCount, anchorIndex);
  }

  function handlePointerDown(event: React.PointerEvent<SVGSVGElement>) {
    event.currentTarget.setPointerCapture(event.pointerId);
    dragState.current = {
      pointerX: event.clientX,
      startIndex: boundedViewport.startIndex,
      endIndex: boundedViewport.endIndex,
    };
  }

  function handlePointerMove(event: React.PointerEvent<SVGSVGElement>) {
    if (!dragState.current) return;
    const deltaPixels = event.clientX - dragState.current.pointerX;
    const currentCount = dragState.current.endIndex - dragState.current.startIndex + 1;
    const deltaIndex = Math.round((deltaPixels / plotWidth) * Math.max(1, currentCount - 1));
    setViewport({
      startIndex: dragState.current.startIndex - deltaIndex,
      endIndex: dragState.current.endIndex - deltaIndex,
    });
  }

  function handlePointerUp(event: React.PointerEvent<SVGSVGElement>) {
    if (event.currentTarget.hasPointerCapture(event.pointerId)) {
      event.currentTarget.releasePointerCapture(event.pointerId);
    }
    dragState.current = null;
  }

  const visualization = (
    <section ref={dialogRef} tabIndex={expanded ? -1 : undefined} className={`replay-visualization${expanded ? " expanded" : ""}`} aria-labelledby="replay-visualization-heading" role={expanded ? "dialog" : undefined} aria-modal={expanded || undefined}>
      <div className="result-heading">
        <div>
          <p className="eyebrow">Replay visualization</p>
          <h3 id="replay-visualization-heading">{grid?.adaptive ? "Price path, adaptive epochs, and executed trades" : "Price path, grid, and executed trades"}</h3>
          <p className="section-copy">
            The yellow line is market price. Green markers are buys, red markers are sells, and the numbered trade links connect each completed buy to its sell. The table below gives the exact executed prices and timestamps.
          </p>
        </div>
        <button ref={expandTriggerRef} type="button" onClick={() => setExpanded((value) => !value)} aria-expanded={expanded} aria-label={expanded ? "Close expanded replay chart" : "Open expanded replay chart"}>
          {expanded ? "Close analysis" : "Open analysis"}
        </button>
      </div>

      <div className="chart-legend">
        <span><i className="legend-swatch price" />Replay price path</span>
        {!grid?.adaptive && <span><i className="legend-swatch grid" />Grid levels</span>}
        <span><i className="legend-swatch buy" />Buy entries</span>
        <span><i className="legend-swatch sell" />Sell exits</span>
      </div>

      <div className="chart-toolbar">
        <div className="chart-toolbar-group">
          <button type="button" onClick={() => zoom(0.8)} disabled={!canZoomIn} aria-label="Zoom in replay chart">Zoom in</button>
          <button type="button" onClick={() => zoom(1.25)} disabled={!canZoomOut} aria-label="Zoom out replay chart">Zoom out</button>
          <button type="button" onClick={resetViewport} disabled={!canZoomOut} aria-label="Reset replay chart zoom">Reset</button>
          {expanded && <span className="chart-key-hint">Esc closes</span>}
        </div>
        <span className="chart-viewport-label">
          Visible points: {visiblePrices.length.toLocaleString("en-US")} / {prices.length.toLocaleString("en-US")} · Drag to pan · Wheel to zoom
        </span>
      </div>

      <svg
        className="replay-chart"
        viewBox={`0 0 ${width} ${height}`}
        role="img"
        aria-label={grid?.adaptive ? "Replay price path with executed trades" : "Replay price path with grid levels and executed trades"}
        onWheel={handleWheel}
        onPointerDown={handlePointerDown}
        onPointerMove={handlePointerMove}
        onPointerUp={handlePointerUp}
        onPointerLeave={handlePointerUp}
      >
        <defs>
          <linearGradient id="priceGlow" x1="0" x2="1" y1="0" y2="0">
            <stop offset="0%" stopColor="#f0b90b" stopOpacity="0.65" />
            <stop offset="100%" stopColor="#fcd535" stopOpacity="1" />
          </linearGradient>
        </defs>

        <rect x="0" y="0" width={width} height={height} rx="18" className="chart-bg" />

        {[domainYMin, ...(grid?.adaptive ? [] : [grid?.lower, grid?.center, grid?.upper]), domainYMax]
          .filter((value): value is number => typeof value === "number" && Number.isFinite(value))
          .map((value, index) => (
            <g key={`axis-${index}`}>
              <line x1={padding.left} x2={width - padding.right} y1={yAt(value)} y2={yAt(value)} className="chart-axis-line" />
              <text x={14} y={yAt(value) + 4} className="chart-axis-label">{formatChartPrice(value, quoteAsset)}</text>
            </g>
          ))}

        {gridLevels.map((level, index) => (
          <line
            key={`grid-${index}`}
            x1={padding.left}
            x2={width - padding.right}
            y1={yAt(level)}
            y2={yAt(level)}
            className={Math.abs(level - (grid?.center ?? Number.NaN)) < 1e-9 ? "chart-grid-line center" : "chart-grid-line"}
          />
        ))}

        <path d={pricePath} className="chart-price-path" />

        {markerTrades.map(({ trade, label }) => {
          const entryX = typeof trade.entry_x === "number" ? xAt(trade.entry_x) : null;
          const entryY = typeof trade.entry_price === "number" ? yAt(trade.entry_price) : null;
          const exitX = typeof trade.exit_x === "number" ? xAt(trade.exit_x) : null;
          const exitY = typeof trade.exit_price === "number" ? yAt(trade.exit_price) : null;
          return entryX !== null && entryY !== null && exitX !== null && exitY !== null
            ? <line key={`trade-link-${label}`} x1={entryX} y1={entryY} x2={exitX} y2={exitY} className="chart-trade-link" />
            : null;
        })}

        {markerTrades.flatMap(({ trade, label }) => {
          const entryX = typeof trade.entry_x === "number" ? xAt(trade.entry_x) : null;
          const entryY = typeof trade.entry_price === "number" ? yAt(trade.entry_price) : null;
          const exitX = typeof trade.exit_x === "number" ? xAt(trade.exit_x) : null;
          const exitY = typeof trade.exit_price === "number" ? yAt(trade.exit_price) : null;
          return [
            entryX !== null && entryY !== null
              ? <g key={`entry-${label}`}>
                <circle cx={entryX} cy={entryY} r="5" className="chart-trade-entry" />
                <text x={entryX + 8} y={entryY - 8 - (label % 3) * 12} className="chart-marker-label buy">B{label}</text>
                <title>{`Buy B${label} · ${trade.entry_price?.toFixed(5)} ${quoteAsset} · ${trade.opened_at ?? "unknown time"}`}</title>
              </g>
              : null,
            exitX !== null && exitY !== null
              ? <g key={`exit-${label}`}>
                <rect x={exitX - 4.5} y={exitY - 4.5} width="9" height="9" rx="2" className="chart-trade-exit" />
                <text x={exitX + 8} y={exitY + 14 + (label % 3) * 12} className="chart-marker-label sell">S{label}</text>
                <title>{`Sell S${label} · ${trade.exit_price?.toFixed(5)} ${quoteAsset} · ${trade.closed_at ?? "unknown time"}`}</title>
              </g>
              : null,
          ];
        })}

        {timeTicks.map((tick, index) => <g key={`time-tick-${index}`}>
          <line x1={xAt(tick.x)} x2={xAt(tick.x)} y1={padding.top} y2={height - padding.bottom} className="chart-time-line" />
          <text x={xAt(tick.x)} y={height - 10} textAnchor={index === 0 ? "start" : index === timeTicks.length - 1 ? "end" : "middle"} className="chart-time-label">{formatUtcDateTime(tick.timestamp)}</text>
        </g>)}
      </svg>

      <div className="summary-grid">
        <article><span>Grid range</span><strong>{grid?.adaptive ? "Changes by grid-plan epoch" : grid?.lower !== undefined && grid?.upper !== undefined ? `${formatChartPrice(grid.lower, quoteAsset)} → ${formatChartPrice(grid.upper, quoteAsset)}` : "Unavailable"}</strong></article>
        <article><span>Replay points drawn</span><strong>{prices.length.toLocaleString("en-US")}</strong></article>
        <article><span>Trades marked</span><strong>{markerTrades.length.toLocaleString("en-US")}{markersSampled ? ` of ${visibleTrades.length.toLocaleString("en-US")}` : ""}</strong></article>
        <article><span>Current replay verdict</span><strong>{run.primary_result.verdict}</strong></article>
      </div>

      <div className="chart-analysis-grid">
        <div className="chart-analysis-panel">
          <p className="eyebrow">Executed trade timeline</p>
          <h4>When each buy became a sell</h4>
          {trades.length === 0 ? <p className="note">No completed trades are present in this run record.</p> : <div className="chart-table-wrap">
            {markersSampled && <p className="note">The chart shows an even sample of {markerTrades.length.toLocaleString("en-US")} of {visibleTrades.length.toLocaleString("en-US")} visible trade markers. Every completed trade is listed in the table below.</p>}
            <table className="chart-table">
              <thead><tr><th>Trade</th><th>Buy price / time</th><th>Sell price / time</th><th>Quantity</th><th>P&amp;L</th></tr></thead>
              <tbody>{pagedTrades.map((trade, offset) => {
                const index = tradePageStart + offset;
                return <tr key={`trade-row-${index}`}>
                  <th scope="row">B{index + 1} → S{index + 1}</th>
                  <td><strong>{typeof trade.entry_price === "number" ? formatChartPrice(trade.entry_price, quoteAsset) : "Price unavailable"}</strong><span>{trade.opened_at ? formatUtcDateTime(trade.opened_at) : "Time unavailable"}</span></td>
                  <td><strong>{typeof trade.exit_price === "number" ? formatChartPrice(trade.exit_price, quoteAsset) : "Price unavailable"}</strong><span>{trade.closed_at ? formatUtcDateTime(trade.closed_at) : "Time unavailable"}</span></td>
                  <td>{trade.qty?.toFixed(6) ?? "—"}</td>
                  <td className={typeof trade.pnl === "number" && trade.pnl >= 0 ? "positive" : "negative"}>{typeof trade.pnl === "number" ? formatChartPrice(trade.pnl, quoteAsset) : "—"}</td>
                </tr>;
              })}</tbody>
            </table>
            {tradePageCount > 1 && <div className="table-pager">
              <button type="button" onClick={() => setTradePage((page) => Math.max(0, page - 1))} disabled={currentTradePage === 0}>Previous</button>
              <span>Trades {(tradePageStart + 1).toLocaleString("en-US")}–{(tradePageStart + pagedTrades.length).toLocaleString("en-US")} of {trades.length.toLocaleString("en-US")}</span>
              <button type="button" onClick={() => setTradePage((page) => Math.min(tradePageCount - 1, page + 1))} disabled={currentTradePage >= tradePageCount - 1}>Next</button>
            </div>}
          </div>}
        </div>
        <div className="chart-analysis-panel">
          {grid?.adaptive ? <>
            <p className="eyebrow">Adaptive ladder</p>
            <h4>Rung activity requires epoch evidence</h4>
            <p className="note">Rung identity changes by grid-plan epoch. This run record exposes exact executed prices, but it does not bind each completed trade to its source epoch and rung, so Studio does not infer that mapping.</p>
          </> : <>
            <p className="eyebrow">Configured ladder</p>
            <h4>Which rungs show observed activity</h4>
            <p className="note">This run record exposes configured levels and completed trades. It does not expose every rejected or still-resting order, so “no observed fill” is not the same as “order was never submitted.”</p>
            <div className="rung-list">{rungRows.map((row) => <div className="rung-row" key={`rung-${row.index}`}><span className={`rung-side ${row.side.toLowerCase()}`}>{row.side}</span><strong>{row.index + 1}</strong><span>{formatChartPrice(row.level, quoteAsset)}</span><span className="rung-status">{row.entries > 0 ? `${row.entries} buy fill${row.entries === 1 ? "" : "s"}` : row.exits > 0 ? `${row.exits} sell fill${row.exits === 1 ? "" : "s"}` : "No observed fill"}</span></div>)}</div>
          </>}
        </div>
      </div>
    </section>
  );
  return expanded ? createPortal(visualization, document.body) : visualization;
}

type AdaptiveEpoch = {
  epoch_index: number;
  bar_index: number;
  timestamp: string | null;
  reason: "initial" | "recenter";
  lower: number;
  upper: number;
  levels: number;
  previous_lower: number | null;
  previous_upper: number | null;
  cancelled_order_tags: string[];
};

type AdaptiveEvidence = {
  adaptive: true;
  range_policy: "rolling" | "atr";
  requested_configuration: Record<string, unknown>;
  effective_configuration: Record<string, unknown>;
  warm_up: { lookback: number; atr_period: number; first_epoch_bar_index: number | null };
  initial_epoch: AdaptiveEpoch | null;
  epochs: AdaptiveEpoch[];
  recenter_events: AdaptiveEpoch[];
  recenter_count: number;
  message: string;
  provenance: { computed: boolean; source: string; no_lookahead: string };
  candidate_eligible: boolean;
  candidate_eligibility_reason: string;
};

function isAdaptiveEvidence(value: unknown): value is AdaptiveEvidence {
  return !!value && typeof value === "object" && (value as { adaptive?: unknown }).adaptive === true;
}

function AdaptiveEvidencePanel({ result, quoteAsset }: { result: StudioBacktestResult; quoteAsset: string }) {
  const raw = (result as Record<string, unknown>).adaptive_evidence;
  const evidence = isAdaptiveEvidence(raw) ? raw : null;

  if (!evidence) {
    return (
      <div className="focus-card">
        <div className="result-heading">
          <div>
            <p className="eyebrow">Grid mode</p>
            <h3><span className="adaptive-evidence-badge fixed">Fixed grid</span></h3>
            <p className="section-copy">This run used a single, unchanging lower/upper bound for the whole replay window. No range policy, warm-up, or re-centring applies.</p>
          </div>
        </div>
      </div>
    );
  }

  return (
    <div className="focus-card" aria-label="Adaptive grid evidence">
      <div className="result-heading">
        <div>
          <p className="eyebrow">Grid mode</p>
          <h3><span className="adaptive-evidence-badge">Adaptive grid · {evidence.range_policy === "atr" ? "ATR range" : "Rolling range"}</span></h3>
          <p className="section-copy">{evidence.message}</p>
        </div>
        <span className={evidence.candidate_eligible ? "verdict" : "verdict caution"}>
          {evidence.candidate_eligible ? "Candidate-eligible" : "Not candidate-eligible"}
        </span>
      </div>
      <p className="note">{evidence.candidate_eligibility_reason}</p>
      <div className="summary-grid">
        <article><span>Warm-up</span><strong>lookback {evidence.warm_up.lookback} · ATR period {evidence.warm_up.atr_period}</strong></article>
        <article><span>First epoch bar</span><strong>{evidence.warm_up.first_epoch_bar_index ?? "never reached"}</strong></article>
        <article><span>Total grid-plan epochs</span><strong>{evidence.epochs.length}</strong></article>
        <article><span>Recenter events</span><strong>{evidence.recenter_count}</strong></article>
      </div>
      {evidence.initial_epoch && (
        <div className="focus-summary">
          <div>
            <strong>Initial range</strong>
            <span>{evidence.initial_epoch.lower.toFixed(2)} → {evidence.initial_epoch.upper.toFixed(2)} {quoteAsset}</span>
          </div>
          <div>
            <strong>Built at bar</strong>
            <span>{evidence.initial_epoch.bar_index}{evidence.initial_epoch.timestamp ? ` · ${new Date(evidence.initial_epoch.timestamp).toLocaleString()}` : ""}</span>
          </div>
        </div>
      )}
      {evidence.epochs.length > 0 && (
        <ExpandableInfo title={`Show grid-plan epoch timeline (${evidence.epochs.length})`}>
          <ol className="epoch-timeline">
            {evidence.epochs.map((epoch) => (
              <li key={epoch.epoch_index} className={epoch.reason === "recenter" ? "epoch-card recenter" : "epoch-card"}>
                <strong>Epoch {epoch.epoch_index} · {epoch.reason === "recenter" ? "Re-centre" : "Initial"}</strong>
                <span>Range {epoch.lower.toFixed(2)} → {epoch.upper.toFixed(2)} {quoteAsset} · {epoch.levels} rungs</span>
                {epoch.reason === "recenter" && epoch.previous_lower !== null && epoch.previous_upper !== null && (
                  <span>Previous range {epoch.previous_lower.toFixed(2)} → {epoch.previous_upper.toFixed(2)} {quoteAsset} · cancelled {epoch.cancelled_order_tags.length} order tag(s)</span>
                )}
                <span>Bar {epoch.bar_index}{epoch.timestamp ? ` · ${new Date(epoch.timestamp).toLocaleString()}` : ""}</span>
              </li>
            ))}
          </ol>
          <table className="epoch-table">
            <caption>Grid-plan epoch history (accessible table alternative)</caption>
            <thead>
              <tr><th>Epoch</th><th>Reason</th><th>Bar</th><th>Lower</th><th>Upper</th><th>Levels</th><th>Cancelled orders</th></tr>
            </thead>
            <tbody>
              {evidence.epochs.map((epoch) => (
                <tr key={`row-${epoch.epoch_index}`}>
                  <td>{epoch.epoch_index}</td>
                  <td>{epoch.reason}</td>
                  <td>{epoch.bar_index}</td>
                  <td>{epoch.lower.toFixed(2)}</td>
                  <td>{epoch.upper.toFixed(2)}</td>
                  <td>{epoch.levels}</td>
                  <td>{epoch.cancelled_order_tags.length}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </ExpandableInfo>
      )}
      <p className="note">
        Provenance: {evidence.provenance.source}. {evidence.provenance.no_lookahead}
      </p>
    </div>
  );
}

function Results({ run }: { run: StudioBacktestRun }) {
  const result = run.primary_result;
  const quoteAsset = run.provenance?.quote_asset ?? "USDT";
  const specification = run.specification as SubmittedSpecification;
  const submittedLower = specification.grid?.lower;
  const submittedUpper = specification.grid?.upper;
  const submittedLevels = specification.grid?.levels;
  const submittedSpacing = specification.grid?.spacing;
  const submittedQuoteSize = specification.sizing?.value;
  const submittedInitialCash = specification.initial_cash;
  const submittedCenter = submittedLower !== undefined && submittedUpper !== undefined
    ? (submittedLower + submittedUpper) / 2
    : null;
  const zeroTradeRun = result.completed_trades === 0;

  return (
    <section className="results">
      <div className="sr-only" role="status" aria-live="polite" aria-atomic="true">
        Completed {run.result.symbol} research run. Verdict: {result.verdict}.
      </div>
      <div className="result-heading">
        <div>
          <p className="eyebrow">Completed research run</p>
          <h2>{run.result.symbol} result</h2>
          <p className="section-copy">
            {run.provenance
              ? "This run replayed locally verified production candles."
              : "This run used the synthetic research sandbox and conservative candle execution assumptions."}
          </p>
        </div>
        <span className="verdict">{result.verdict}</span>
      </div>
      <div className="metrics">
        <article className="primary"><span>Net return</span><strong>{formatPercent(result.net_return)}</strong></article>
        <article><span>Final equity</span><strong>{formatMoney(result.final_equity, quoteAsset)}</strong></article>
        <article><span>Max drawdown</span><strong>{formatPercent(result.max_drawdown)}</strong></article>
        <article><span>Completed trades</span><strong>{result.completed_trades}</strong></article>
        <article><span>Fees paid</span><strong>{formatMoney(result.fees_paid, quoteAsset)}</strong></article>
      </div>
      <div className="record">
        <span>Authoritative local record</span>
        <code>{run.id}</code>
        <span>Saved by the research service · {new Date(run.created_at).toLocaleString()}</span>
      </div>
      {(submittedLower !== undefined || submittedUpper !== undefined || submittedQuoteSize !== undefined) && (
        <div className="focus-summary">
          <div>
            <strong>Submitted bounds</strong>
            <span>{submittedLower?.toFixed(2) ?? "—"} → {submittedUpper?.toFixed(2) ?? "—"} {quoteAsset}</span>
          </div>
          <div>
            <strong>Submitted grid center</strong>
            <span>{submittedCenter !== null ? `${submittedCenter.toFixed(2)} ${quoteAsset}` : "Unavailable"}</span>
          </div>
          <div>
            <strong>Submitted ladder</strong>
            <span>{submittedLevels ?? "—"} rung prices · {submittedSpacing ?? "—"} spacing</span>
          </div>
          <div>
            <strong>Submitted order sizing</strong>
            <span>{submittedQuoteSize !== undefined ? formatMoney(submittedQuoteSize, quoteAsset) : "Unavailable"} per order · {submittedInitialCash !== undefined ? formatMoney(submittedInitialCash, quoteAsset) : "—"} starting cash</span>
          </div>
        </div>
      )}
      <ReplayVisualization run={run} />
      <AdaptiveEvidencePanel result={run.result} quoteAsset={quoteAsset} />
      {zeroTradeRun && (
        <div className="production-provenance zero-trade-callout">
          <div>
            <strong>NO ORDER FILLS WERE RECORDED</strong>
            <span>This submitted grid never executed a fill during the selected replay window, so the full grid allocation remained held as quote asset and no base asset was acquired.</span>
          </div>
          <div>
            <strong>SUBMITTED GRID FACTS</strong>
            <span>{submittedLevels ?? "—"} rung prices · {submittedSpacing ?? "—"} spacing · center {submittedCenter !== null ? `${submittedCenter.toFixed(2)} ${quoteAsset}` : "unavailable"}</span>
          </div>
        </div>
      )}
      {run.provenance ? (
        <>
          <div className="summary-grid">
            <article><span>History source</span><strong>Official Binance Spot archive</strong></article>
            <article><span>Symbol</span><strong>{run.provenance.symbol}</strong></article>
            <article><span>Verified candles</span><strong>{run.provenance.candle_count.toLocaleString("en-US")}</strong></article>
            <article><span>Selected range</span><strong>{rangeDays(run.provenance.requested_start, run.provenance.requested_end)} days</strong></article>
          </div>
          <ExpandableInfo title="Show technical provenance">
            <div className="production-provenance">
              <div><strong>PRODUCTION HISTORY</strong><span>Official Binance Spot archive</span></div>
              <div><strong>TESTNET HISTORY NOT USED</strong><span>Testnet is not profitability evidence</span></div>
              <div><strong>{run.provenance.symbol}</strong><span>{rangeLabel({ start: run.provenance.requested_start, end: run.provenance.requested_end })} · {run.provenance.candle_count.toLocaleString("en-US")} candles</span></div>
              <div><strong>Coverage</strong><span>{new Date(run.provenance.coverage.first_verified_open_time).toISOString()} → {new Date(run.provenance.coverage.last_verified_open_time).toISOString()}</span></div>
              {run.provenance.catalog_identity && <><span>Catalog identity</span><IdentityValue value={run.provenance.catalog_identity} /></>}
              <span>Dataset identity</span><IdentityValue value={run.provenance.dataset_id} />
              <span>Manifest identity</span><IdentityValue value={run.provenance.manifest_identity} />
              <span>Partition identities</span><code>{run.provenance.partition_identities.join(", ")}</code>
              <span>Deterministic backtest fingerprint</span><IdentityValue value={run.provenance.backtest_fingerprint} />
            </div>
          </ExpandableInfo>
        </>
      ) : (
        <ExpandableInfo title="Show simulation caveats">
          <div className="production-provenance">
            <div><strong>CANDLE SIMULATION ONLY</strong><span>{run.result.simulation?.canonical_core ? "Canonical adaptive core" : "Research candle harness"}</span></div>
            <div><strong>NOT VENUE EXECUTION PROOF</strong><span>{run.result.simulation?.limitations?.[0] ?? "Candle fills remain conservative assumptions."}</span></div>
          </div>
        </ExpandableInfo>
      )}
    </section>
  );
}

function ExperimentsJobCard({ job, onCancel }: { job: ExperimentsJob; onCancel(): void }) {
  const quoteAsset = job.result?.provenance?.quote_asset ?? "USDT";
  const active = activeExperimentsJob(job);
  return (
    <section className="research-job" aria-labelledby={`experiments-job-${job.id}`}>
      <div className="result-heading">
        <div>
          <p className="eyebrow">Durable experiment job</p>
          <h2 id={`experiments-job-${job.id}`}>{job.status} · {job.phase}</h2>
        </div>
        <span className="scope">{job.progress}%</span>
      </div>
      <div className="job-progress"><div style={{ width: `${job.progress}%` }} /></div>
      <div className="production-provenance">
        <div><strong>Job id</strong><code>{job.id}</code></div>
        <div><strong>Request identity</strong><code>{job.identity.request}</code></div>
        <div><strong>Dataset identity</strong><code>{job.identity.dataset}</code></div>
        <div><strong>Requested size</strong><span>{job.performance_budget.requested_candles.toLocaleString("en-US")} candles · {job.performance_budget.requested_range_days.toFixed(2)} days</span></div>
        <div><strong>Elapsed</strong><span>{job.elapsed_seconds}s</span></div>
        {job.cache_hit && <div><strong>Cache</strong><span>Reused sealed result {job.cached_from_job_id ?? "—"}</span></div>}
      </div>
      {job.error && <p className="error" role="alert">{job.error}</p>}
      {job.result && (
        <div className="metrics">
          <article className="primary"><span>Net return</span><strong>{formatPercent(job.result.primary_result.net_return)}</strong></article>
          <article><span>Final equity</span><strong>{formatMoney(job.result.primary_result.final_equity, quoteAsset)}</strong></article>
          <article><span>Completed trades</span><strong>{job.result.primary_result.completed_trades}</strong></article>
          <article><span>Run record</span><strong>{job.result.id}</strong></article>
        </div>
      )}
      {active && <button type="button" title="Cancellation takes effect at the next phase checkpoint, not instantly — the in-flight phase always finishes first." onClick={onCancel}>Cancel job</button>}
    </section>
  );
}

function ResearchJobCard({ job, onCancel }: { job: ResearchJob; onCancel(): void }) {
  const [selected, setSelected] = useState<string>();
  const result = job.result;
  const event = result?.visualization.overlays.find((item) => item.event_id === selected);
  return <section className="research-job" aria-labelledby="research-job-heading">
    <div className="result-heading"><div><p className="eyebrow">Durable adaptive research job</p><h2 id="research-job-heading">{job.status} · {job.phase}</h2></div><span className="scope">{job.progress}%</span></div>
    <div className="job-progress"><div style={{ width: `${job.progress}%` }} /></div>
    <div className="production-provenance"><span>Job identity</span><code>{job.identity.job}</code><span>Dataset</span><code>{job.identity.dataset}</code><span>Code · schema · seed</span><code>{job.identity.code} · {job.identity.schema} · {job.identity.seed}</code></div>
    {job.error && <p className="error" role="alert">{job.error} · prior checkpoints remain available for resume.</p>}
    {result && <>
      <div className="metrics"><article className="primary"><span>Net return</span><strong>{formatPercent(result.net_return)}</strong></article><article><span>Completed cycles</span><strong>{result.completed_cycles}</strong></article><article><span>Max drawdown</span><strong>{formatPercent(result.max_drawdown)}</strong></article><article><span>Fees</span><strong>{formatMoney(result.fees_paid)}</strong></article></div>
      <p className="job-note"><strong>Inventory meaning:</strong> {result.inventory_basis}. <strong>Capital boundary:</strong> {result.capital_note}</p>
      <div className="job-gates" aria-label="Non-compensating research gates">{result.gates.map((gate) => <div key={gate.name} className={gate.outcome === "PASSED" ? "gate-pass" : "gate-fail"}><strong>{gate.outcome}</strong><span>{gate.name} · {gate.reason}</span></div>)}</div>
      <div className="job-visualization"><div><strong>Price and causal overlays</strong><span>Past-only adaptation, epoch, transition, fill, cycle, and safety evidence</span></div><div className="job-events">{result.visualization.overlays.map((item) => <button type="button" key={item.event_id} className={item.event_id === selected ? "selected" : ""} onClick={() => setSelected(item.event_id)}><strong>{item.kind}</strong><span>{item.label}</span></button>)}</div>{event && <div className="causal-detail"><strong>Selected evidence · {event.kind}</strong><span>{event.label}</span><code>{event.event_id}</code><span>Causal inputs: {(event.causal_event_ids ?? []).join(", ") || "none"}</span></div>}</div>
    </>}
    {!['COMPLETED', 'CANCELLED'].includes(job.status) && <button type="button" title="Cancellation takes effect at the next phase checkpoint, not instantly — the in-flight phase always finishes first." onClick={onCancel}>Cancel and preserve checkpoint</button>}
  </section>;
}

function CanonicalAdaptiveCard({
  presentation,
  reflectsCurrentSelection,
}: {
  presentation: CanonicalAdaptivePresentation;
  reflectsCurrentSelection: boolean;
}) {
  const plan = presentation.derived_plan;
  const blockedGates = presentation.activation.gates.filter((gate) => gate.outcome !== "PASSED");

  return (
    <section className="insight-card" aria-labelledby="adaptive-seam-heading">
      <div className="result-heading">
        <div>
          <p className="eyebrow">Decision insight</p>
          <h2 id="adaptive-seam-heading">Why this starting grid was suggested</h2>
          <p className="section-copy">
            {reflectsCurrentSelection
              ? <>This card explains the adaptive read for your currently selected {presentation.configuration.base_asset}/{presentation.configuration.quote_asset} symbol and replay-start price in plain language. It does not place orders; it only explains the configuration the canonical seam would accept.</>
              : <>This card explains the adaptive read for an illustrative {presentation.configuration.base_asset}/{presentation.configuration.quote_asset} example in plain language — it does not track the synthetic scenario above. It does not place orders; it only explains the configuration the canonical seam would accept.</>}
          </p>
        </div>
        <span className="scope">{presentation.activation.lifecycle}</span>
      </div>
      <div className="summary-grid">
        <article><span>Current mode</span><strong>{presentation.decision.adaptation_state}</strong></article>
        <article><span>Intent</span><strong>{presentation.decision.intent}</strong></article>
        <article><span>Reason</span><strong>{presentation.decision.reason}</strong></article>
        <article><span>Bootstrap</span><strong>{presentation.activation.ladder_placement_allowed ? "Ready" : "Needs confirmation"}</strong></article>
      </div>
      {plan && (
        <div className="focus-summary">
          <div>
            <strong>Suggested initial range</strong>
            <span>{plan.lower.value} → {plan.upper.value} {presentation.configuration.quote_asset} around activation {plan.activation_price.value}</span>
          </div>
          <div>
            <strong>Operator sizing</strong>
            <span>{presentation.configuration.operator_inputs.fixed_quote_principal.value} {presentation.configuration.quote_asset} per order · {presentation.configuration.rung_count} rungs</span>
          </div>
          <div>
            <strong>Bootstrap obligation</strong>
            <span>{plan.bootstrap_obligation?.gross_base_required.value ?? "0"} {presentation.configuration.base_asset} gross backing inventory</span>
          </div>
        </div>
      )}
      <div className="gate-strip">
        {presentation.activation.gates.map((gate) => (
          <article key={gate.name} className={gate.outcome === "PASSED" ? "gate gate-pass" : "gate gate-warn"}>
            <strong>{gate.outcome}</strong>
            <span>{gate.name}</span>
            <p>{gate.reason}</p>
          </article>
        ))}
      </div>
      <ExpandableInfo title="Show detailed decision evidence">
        <div className="production-provenance">
          <span>Configuration identity</span>
          <code>{presentation.configuration.configuration_id}</code>
          <span>Observation identity</span>
          <code>{presentation.observation.observation_id}</code>
          <span>Canonical event identity</span>
          <code>{presentation.observation.event_id}</code>
          <span>Activation replay fingerprint</span>
          <code>{presentation.activation.replay_fingerprint}</code>
          {plan && <>
            <span>Grid plan epoch identity</span>
            <code>{plan.epoch_id}</code>
            <span>Plan derivation causation</span>
            <code>{plan.derivation_causation_id}</code>
          </>}
          <div>
            <strong>Operator inputs</strong>
            <span>{presentation.configuration.operator_inputs.fixed_quote_principal.value} {presentation.configuration.quote_asset} fixed quote principal · {presentation.configuration.operator_inputs.maximum_quote_capital.value} {presentation.configuration.quote_asset} capital envelope · {presentation.configuration.rung_count} rungs</span>
          </div>
          {plan && <>
            <div>
              <strong>Immutable initial epoch</strong>
              <span>{plan.derivation_semantics} · bounds {plan.lower.value}–{plan.upper.value} {presentation.configuration.quote_asset} · activation {plan.activation_price.value} · {plan.quantized_rungs.length} rungs</span>
            </div>
            <div className="initial-ladder" aria-label="Initial rung ladder">
              {plan.quantized_rungs.map((rung) => (
                <div key={rung.index}>
                  <strong>{rung.role}</strong>
                  <span>Rung {rung.index + 1} · {rung.price.value}</span>
                </div>
              ))}
            </div>
          </>}
          {blockedGates.length > 0 && <div>
            <strong>Why placement is blocked</strong>
            <span>{blockedGates.map((gate) => `${gate.name}: ${gate.reason}`).join(" · ")}</span>
          </div>}
          <div>
            <strong>Legacy comparison</strong>
            <span>{presentation.legacy_comparison.bounded_bars} bars · adaptive {presentation.legacy_comparison.legacy_spacing} legacy grid · effective ATR multiplier {presentation.legacy_comparison.effective_atr_multiplier} · {presentation.legacy_comparison.cancelled_orders} cancellation events</span>
          </div>
          <ul>
            {presentation.legacy_comparison.semantic_differences.map((difference) => (
              <li key={difference}>{difference}</li>
            ))}
          </ul>
        </div>
      </ExpandableInfo>
    </section>
  );
}

/**
 * FE-3/FE-5: shared retry/backoff wrapper for job-status polling loops.
 *
 * A single transient network failure no longer silently ends the polling
 * loop (which previously left the UI stuck showing a stale "RUNNING" status
 * forever). Up to `maxConsecutiveFailures` consecutive failures are retried
 * with linear backoff; only after that budget is exhausted does the loop
 * stop and report a visible "connection lost" message via `onConnectionLost`.
 */
async function pollJobWithRetry<T>(options: {
  isCurrent(): boolean;
  fetchLatest(): Promise<T>;
  isActive(latest: T): boolean;
  onUpdate(latest: T): void;
  onConnectionLost(message: string): void;
  intervalMs?: number;
  maxConsecutiveFailures?: number;
}): Promise<void> {
  const {
    isCurrent,
    fetchLatest,
    isActive,
    onUpdate,
    onConnectionLost,
    intervalMs = 250,
    maxConsecutiveFailures = 3,
  } = options;
  let active = true;
  let consecutiveFailures = 0;
  while (isCurrent() && active) {
    await new Promise((resolve) => window.setTimeout(resolve, intervalMs * (consecutiveFailures + 1)));
    if (!isCurrent()) return;
    try {
      const latest = await fetchLatest();
      consecutiveFailures = 0;
      if (!isCurrent()) return;
      onUpdate(latest);
      active = isActive(latest);
    } catch (reason) {
      consecutiveFailures += 1;
      if (consecutiveFailures >= maxConsecutiveFailures) {
        onConnectionLost(
          reason instanceof Error
            ? `Lost connection to the job status endpoint: ${reason.message}`
            : "Lost connection to the job status endpoint after repeated retries.",
        );
        return;
      }
    }
  }
}

function experimentsJobBody(job: ExperimentsJob): { symbol?: string; start?: string; end?: string } {
  const request = job.request;
  const body = request.run_kind === "production_archive"
    ? request.production_archive
    : request.run_kind === "manifested"
      ? request.manifested
      : request.synthetic;
  if (!body) return {};
  const spec = (body as { spec?: { symbol?: string } }).spec;
  const range = body as { start?: string | null; end?: string | null };
  return {
    symbol: spec?.symbol ?? undefined,
    start: range.start ?? undefined,
    end: range.end ?? undefined,
  };
}

function runKindLabel(kind: ExperimentsJob["run_kind"]): string {
  return kind === "production_archive"
    ? "Production archive"
    : kind === "manifested"
      ? "Manifested"
      : "Synthetic";
}

function RunsWorkspace({ research, latestRun }: { research: ResearchPort; latestRun?: StudioBacktestRun }) {
  const [history, setHistory] = useState<ExperimentsJob[]>([]);
  const [selected, setSelected] = useState<StudioBacktestRun>();
  const [openedJobId, setOpenedJobId] = useState<string>();
  const [loadingId, setLoadingId] = useState<string>();
  const [error, setError] = useState<string>();

  useEffect(() => {
    let current = true;
    research.getExperimentsJobs?.()
      .then((jobs) => {
        if (!current) return;
        const completed = jobs
          .filter((job) => job.status === "COMPLETED")
          .sort((a, b) => (a.updated_at < b.updated_at ? 1 : -1));
        setHistory(completed);
      })
      .catch(() => { if (current) setError("Run history is unavailable right now."); });
    return () => { current = false; };
  }, [research]);

  const openRun = useCallback((job: ExperimentsJob) => {
    if (!research.getExperimentsJob) return;
    setLoadingId(job.id);
    setError(undefined);
    research.getExperimentsJob(job.id)
      .then((full) => {
        if (full.result) {
          setSelected(full.result);
          setOpenedJobId(job.id);
        } else {
          setError("This run record no longer holds a completed result.");
        }
      })
      .catch(() => setError("Could not load that run record."))
      .finally(() => setLoadingId(undefined));
  }, [research]);

  const displayed = selected ?? latestRun;

  if (history.length === 0 && !displayed) {
    return <section className="focus-card"><h2>No completed runs yet</h2><p>Run an experiment first, then return here for its result record.</p></section>;
  }

  return (
    <section className="result-workspace">
      <section className="focus-card run-history">
        <h2>Run history</h2>
        <p>Select a completed run to load its result record. The heavy per-trade replay and timeline load only when you open a run.</p>
        {error && <p className="note">{error}</p>}
        {history.length === 0
          ? <p className="note">No stored run records yet. The most recent run is shown below.</p>
          : <ul className="run-history-list">
              {history.map((job) => {
                const info = experimentsJobBody(job);
                const isActive = openedJobId === job.id;
                const isLoading = loadingId === job.id;
                return <li key={job.id}>
                  <button
                    type="button"
                    className={isActive ? "run-history-row active" : "run-history-row"}
                    aria-current={isActive ? "true" : undefined}
                    disabled={isLoading}
                    onClick={() => openRun(job)}
                  >
                    <span className="run-history-symbol">{info.symbol ?? "Run"}</span>
                    <span className="run-history-kind">{runKindLabel(job.run_kind)}</span>
                    <span className="run-history-range">{info.start && info.end ? rangeLabel({ start: info.start, end: info.end }) : "—"}</span>
                    <span className="run-history-date">{new Date(job.updated_at).toLocaleString()}</span>
                    <span className="run-history-status">{isLoading ? "Loading…" : isActive ? "Shown" : "Open"}</span>
                  </button>
                </li>;
              })}
            </ul>}
      </section>
      {displayed && <section className="result-workspace"><h2>{selected ? "Selected run" : "Latest completed run"}</h2><Results run={displayed} /></section>}
    </section>
  );
}

function ResearchWorkspace({ research, view }: { research: ResearchPort; view: Exclude<ResearchView, "projects"> }) {
  const [configuration, setConfiguration] = useState<StudioConfiguration>();
  const [draft, setDraft] = useState<Draft>();
  const [run, setRun] = useState<StudioBacktestRun>();
  const [mode, setMode] = useState<ResearchMode>("production");
  const [stage, setStage] = useState<ResearchStage>("setup");
  const [error, setError] = useState<string>();
  const [catalog, setCatalog] = useState<BinanceEurResearchCatalog>();
  const [panel, setPanel] = useState<FrozenProductionPanel>();
  const [experimentsBrowser, setExperimentsBrowser] = useState<DatasetBrowserResponse>();
  const [catalogBusy, setCatalogBusy] = useState(false);
  const [panelBusy, setPanelBusy] = useState(false);
  const [symbolFilter, setSymbolFilter] = useState("");
  const [selectedSymbol, setSelectedSymbol] = useState("");
  const [selectedVerifiedRangeIndex, setSelectedVerifiedRangeIndex] = useState(0);
  const [selectedVerifiedRangeKey, setSelectedVerifiedRangeKey] = useState<string>();
  const [experimentsJob, setExperimentsJob] = useState<ExperimentsJob>();
  const [submittingExperiments, setSubmittingExperiments] = useState(false);
  const experimentsFeedbackRef = useRef<HTMLDivElement>(null);
  const [canonicalAdaptive, setCanonicalAdaptive] =
    useState<CanonicalAdaptivePresentation>();
  const [researchJobs, setResearchJobs] = useState<ResearchJob[]>([]);
  const [researchJobBusy, setResearchJobBusy] = useState(false);
  const [archiveJobs, setArchiveJobs] = useState<ArchiveSyncJob[]>([]);
  const [walkForwardEvidence, setWalkForwardEvidence] = useState<EvidenceArtifact>();
  const [panelRobustnessEvidence, setPanelRobustnessEvidence] = useState<EvidenceArtifact>();
  const [panelRobustnessJob, setPanelRobustnessJob] = useState<PanelRobustnessJob>();

  function syncSelectedDataset(
    nextPanel: FrozenProductionPanel,
    requestedSymbol?: string,
    requestedRangeIndex?: number,
    requestedVerifiedRangeKey?: string,
    options?: { allowMissingSymbol?: boolean },
  ) {
    const ordered = nextPanel.datasets
      .slice()
      .sort((left, right) => left.display_order - right.display_order);
    const requestedMatch = requestedSymbol
      ? ordered.find((dataset) => dataset.symbol === requestedSymbol)
      : undefined;
    if (requestedSymbol && !requestedMatch && options?.allowMissingSymbol) {
      // The operator explicitly picked a catalog symbol with no local dataset yet.
      // Keep their choice visible instead of silently reverting to another symbol;
      // downstream sections already render an explicit "not synchronized" state
      // when `selected` resolves to undefined.
      setSelectedSymbol(requestedSymbol);
      setSelectedVerifiedRangeIndex(0);
      setSelectedVerifiedRangeKey(undefined);
      setDraft((current) => current ? { ...current, symbol: requestedSymbol } : current);
      return;
    }
    const preferred = requestedMatch ?? ordered[0];
    if (!preferred) return;
    const matchedRangeIndex = requestedVerifiedRangeKey
      ? preferred.verified_ranges.findIndex((range) => rangeKey(range) === requestedVerifiedRangeKey)
      : -1;
    const nextRangeIndex = Math.min(
      matchedRangeIndex >= 0 ? matchedRangeIndex : (requestedRangeIndex ?? 0),
      Math.max(preferred.verified_ranges.length - 1, 0),
    );
    setSelectedSymbol(preferred.symbol);
    setSelectedVerifiedRangeIndex(nextRangeIndex);
    setSelectedVerifiedRangeKey(
      preferred.verified_ranges[nextRangeIndex]
        ? rangeKey(preferred.verified_ranges[nextRangeIndex]!)
        : undefined,
    );
    setDraft((current) => current ? { ...current, symbol: preferred.symbol } : current);
  }

  useEffect(() => {
    let current = true;
    research.getConfiguration().then((value) => {
      if (current) {
        setConfiguration(value);
        setDraft(draftFrom(value));
      }
    }).catch((reason: unknown) => current && setError(reason instanceof Error ? reason.message : "Configuration unavailable"));
    research.getEurCatalog().then((value) => {
      if (!current) return;
      setCatalog(value);
    }).catch((reason: unknown) => current && setError(reason instanceof Error ? reason.message : "EUR catalog unavailable"));
    research.getProductionArchive().then((value) => {
      if (!current) return;
      setPanel(value);
      syncSelectedDataset(value);
    }).catch((reason: unknown) => current && setError(reason instanceof Error ? reason.message : "Production archive unavailable"));
    research.getDatasetBrowser().then((value) => {
      if (!current) return;
      setExperimentsBrowser(value);
    }).catch(() => undefined);
    const experimentsJobId = window.location.hash.match(/experiments\/jobs\/([^/]+)$/)?.[1];
    const panelJobId = window.location.hash.match(/panel-jobs\/([^/]+)$/)?.[1];
    if (experimentsJobId && research.getExperimentsJob) {
      research.getExperimentsJob(experimentsJobId)
        .then((value) => {
          if (!current) return;
          setExperimentsJob(value);
          setMode(value.run_kind === "production_archive" ? "production" : "synthetic");
          if (value.result) {
            setRun(value.result);
            setStage("results");
          }
        })
        .catch(() => undefined);
    }
    if (panelJobId && research.getPanelRobustnessJob) {
      research.getPanelRobustnessJob(panelJobId)
        .then((value) => {
          if (!current) return;
          setPanelRobustnessJob(value);
          if (value.result) setPanelRobustnessEvidence(value.result);
        })
        .catch(() => undefined);
    }
    const runId = !experimentsJobId ? window.location.hash.match(/experiments\/([^/]+)$/)?.[1] : undefined;
    if (runId) {
      research.getBacktest(runId)
        .then((value) => {
          if (!current) return;
          setRun(value);
          setMode(value.provenance?.history_environment === "production" ? "production" : "synthetic");
          setStage("results");
        })
        .catch(() => undefined);
    }
    research.getExperimentsJobs?.().then((value) => {
      if (!current || experimentsJobId || runId) return;
      const owned = readOwnedExperimentsJobIds();
      // Only reattach to an in-flight job if this browser actually started it.
      // A terminal job (completed/cancelled/failed) is safe to surface as the
      // last result, but a foreign or orphaned active job must never disable
      // this browser's run button as if it were the operator's own submission.
      const latest = value.find((job) => !activeExperimentsJob(job) || owned.includes(job.id));
      if (!latest) return;
      setExperimentsJob(latest);
      // The list endpoint returns lightweight summaries (no heavy per-bar
      // evidence). Fetch the full result for a terminal job on demand so the
      // last completed run can still be surfaced after a Studio restart.
      if (!activeExperimentsJob(latest) && research.getExperimentsJob) {
        research.getExperimentsJob(latest.id).then((full) => {
          if (!current) return;
          setExperimentsJob(full);
          if (full.result) {
            setRun(full.result);
            setMode(full.run_kind === "production_archive" ? "production" : "synthetic");
            setStage("results");
          }
        }).catch(() => undefined);
      }
    }).catch(() => undefined);
    research.getResearchJobs?.().then((value) => current && setResearchJobs(value)).catch(() => undefined);
    research.getArchiveSyncJobs?.().then((value) => current && setArchiveJobs(value)).catch(() => undefined);
    const archiveTimer = window.setInterval(() => {
      research.getArchiveSyncJobs?.().then((value) => current && setArchiveJobs(value)).catch(() => undefined);
    }, 2000);
    return () => { current = false; window.clearInterval(archiveTimer); };
  }, [research]);

  useEffect(() => {
    if (!experimentsJob || !research.getExperimentsJob || !activeExperimentsJob(experimentsJob)) return;
    let current = true;
    void pollJobWithRetry<ExperimentsJob>({
      isCurrent: () => current,
      fetchLatest: () => research.getExperimentsJob!(experimentsJob.id),
      isActive: activeExperimentsJob,
      onUpdate: (latest) => {
        setExperimentsJob(latest);
        if (latest.result) {
          setRun(latest.result);
          setStage("results");
          setMode(latest.run_kind === "production_archive" ? "production" : "synthetic");
        }
      },
      onConnectionLost: (message) => setError(message),
    });
    return () => {
      current = false;
    };
  }, [experimentsJob, research]);

  useEffect(() => {
    if (!panelRobustnessJob || !research.getPanelRobustnessJob || !activePanelRobustnessJob(panelRobustnessJob)) return;
    let current = true;
    void pollJobWithRetry<PanelRobustnessJob>({
      isCurrent: () => current,
      fetchLatest: () => research.getPanelRobustnessJob!(panelRobustnessJob.id),
      isActive: activePanelRobustnessJob,
      onUpdate: (latest) => {
        setPanelRobustnessJob(latest);
        if (latest.result) setPanelRobustnessEvidence(latest.result);
      },
      onConnectionLost: (message) => setError(message),
    });
    return () => {
      current = false;
    };
  }, [panelRobustnessJob, research]);

  const activeResearchJobIds = researchJobs.filter(activeResearchJob).map((job) => job.id).join(",");

  useEffect(() => {
    if (!research.getResearchJob || !activeResearchJobIds) return;
    let current = true;
    const jobIds = activeResearchJobIds.split(",");
    jobIds.forEach((jobId) => {
      void pollJobWithRetry<ResearchJob>({
        isCurrent: () => current,
        fetchLatest: () => research.getResearchJob!(jobId),
        isActive: activeResearchJob,
        onUpdate: (latest) => {
          setResearchJobs((existing) => existing.map((item) => item.id === latest.id ? latest : item));
        },
        onConnectionLost: (message) => setError(message),
      });
    });
    return () => {
      current = false;
    };
  }, [activeResearchJobIds, research]);

  async function refreshCatalog() {
    setCatalogBusy(true);
    setError(undefined);
    try {
      setCatalog(await research.getEurCatalog(true));
    } catch (reason) {
      setError(reason instanceof Error ? reason.message : "EUR catalog refresh failed");
    } finally {
      setCatalogBusy(false);
    }
  }

  function selectProductionSymbol(symbol: string) {
    if (!panel || panel.datasets.length === 0) {
      setSelectedSymbol(symbol);
      setSelectedVerifiedRangeKey(undefined);
      setDraft((current) => current ? { ...current, symbol } : current);
      return;
    }
    syncSelectedDataset(panel, symbol, 0, undefined, { allowMissingSymbol: true });
  }

  function selectVerifiedRange(rangeIndex: number) {
    setSelectedVerifiedRangeIndex(rangeIndex);
    setSelectedVerifiedRangeKey(
      selected?.verified_ranges[rangeIndex]
        ? rangeKey(selected.verified_ranges[rangeIndex]!)
        : undefined,
    );
  }

  async function refreshPanel() {
    setPanelBusy(true);
    setError(undefined);
    try {
      const [refreshed, refreshedBrowser] = await Promise.all([
        research.getProductionArchive(true),
        research.getDatasetBrowser(),
      ]);
      setPanel(refreshed);
      setExperimentsBrowser(refreshedBrowser);
      syncSelectedDataset(
        refreshed,
        selectedSymbol,
        selectedVerifiedRangeIndex,
        selectedVerifiedRangeKey,
        { allowMissingSymbol: true },
      );
    } catch (reason) {
      setError(reason instanceof Error ? reason.message : "Production archive refresh failed");
    } finally {
      setPanelBusy(false);
    }
  }

  async function synchronizePanel() {
    setError(undefined);
    await startArchiveSync();
  }

  async function startArchiveSync(symbol?: string) {
    if (!research.startArchiveSync) return;
    try {
      const created = await research.startArchiveSync(symbol);
      setArchiveJobs((current) => [created, ...current.filter((job) => job.id !== created.id)]);
    } catch (reason) {
      setError(reason instanceof Error ? reason.message : "Archive synchronization could not be started");
    }
  }

  const handoffSelectedDataset = useCallback(
    (symbol: string, preferredRangeKey?: string) => {
      if (panel) syncSelectedDataset(panel, symbol, undefined, preferredRangeKey, { allowMissingSymbol: true });
      else {
        setSelectedSymbol(symbol);
        setSelectedVerifiedRangeKey(preferredRangeKey);
      }
    },
    [panel],
  );

  function completeRun(completed: StudioBacktestRun, route = `#/research/experiments/${completed.id}`) {
    setRun(completed);
    setStage("results");
    window.history.replaceState(null, "", route);
    window.scrollTo({ top: 0, behavior: "smooth" });
  }

  async function startExperimentsJob(request: ExperimentsJobRequest, nextMode: ResearchMode) {
    if (!research.createExperimentsJob) {
      setError("This build cannot start experiment jobs (no backend job port is wired).");
      return;
    }
    setError(undefined);
    setSubmittingExperiments(true);
    try {
      const created = await research.createExperimentsJob(request);
      rememberOwnedExperimentsJobId(created.id);
      setExperimentsJob(created);
      setMode(nextMode);
      window.history.replaceState(null, "", experimentJobRoute(created.id));
      if (created.result) completeRun(created.result, experimentJobRoute(created.id));
    } catch (reason) {
      setError(reason instanceof Error ? reason.message : "Backtest job failed");
    } finally {
      setSubmittingExperiments(false);
    }
  }

  async function runSynthetic() {
    if (!draft) return;
    setRun(undefined);
    setExperimentsJob(undefined);
    setStage("setup");
    const errors = validateDraft(draft, "synthetic");
    if (Object.keys(errors).length > 0) {
      setError("Fix the configuration before running: " + Object.values(errors).join("; "));
      return;
    }
    await startExperimentsJob(
      { run_kind: "synthetic", synthetic: requestFrom(draft) },
      "synthetic",
    );
  }

  async function submit(event: FormEvent) {
    event.preventDefault();
    await runSynthetic();
  }

  async function startAdaptiveResearch() {
    if (!draft || !research.createResearchJob || !research.getResearchJob) return;
    setResearchJobBusy(true); setError(undefined);
    try {
      const baseRequest = requestFrom(draft);
      const baseSpec = (baseRequest.spec ?? {}) as ResearchJobRequest["spec"];
      const request: ResearchJobRequest = {
        spec: { ...baseSpec, initial_cash: draft.initialCash, grid: { ...(baseSpec.grid ?? {}), adaptive: true } } as ResearchJobRequest["spec"],
        dataset_identity: selected?.dataset_id ?? `admitted-production:${draft.symbol}`,
        venue_rules_identity: "binance-spot-rules/v1",
        fee_identity: `maker:${draft.makerFee};taker:${draft.takerFee}`,
        execution_model_identity: "candle-conservative/v1",
        schema_identity: "studio-research-job/v1",
        seed: draft.seed,
      };
      // FE-4: creation only registers the job; the mount-driven activeResearchJobIds-keyed
      // effect below owns all polling for it, so there is exactly one polling loop per job.
      const created = await research.createResearchJob(request);
      setResearchJobs((current) => [created, ...current.filter((item) => item.id !== created.id)]);
    } catch (reason) { setError(reason instanceof Error ? reason.message : "Adaptive research job failed"); }
    finally { setResearchJobBusy(false); }
  }

  async function cancelAdaptiveResearch(jobId: string) {
    if (!research.cancelResearchJob) return;
    const cancelled = await research.cancelResearchJob(jobId);
    setResearchJobs((current) => current.map((item) => item.id === cancelled.id ? cancelled : item));
  }

  async function runProduction() {
    if (!draft || !panel) return;
    setRun(undefined);
    setExperimentsJob(undefined);
    setStage("setup");
    const errors = validateDraft(draft, "production");
    if (Object.keys(errors).length > 0) {
      setError("Fix the configuration before running: " + Object.values(errors).join("; "));
      return;
    }
    const selectedDataset = panel.datasets.find((item) => item.symbol === selectedSymbol);
    const selectedRange = selectedDataset?.verified_ranges[selectedVerifiedRangeIndex]
      ?? selectedDataset?.verified_ranges[0];
    if (!selectedDataset || !selectedRange) {
      setError("Select a verified production range before running.");
      return;
    }
    const replayStartPrice = Number(selectedRange.start_open_price);
    const referenceIssue = productionReferenceError(draft, replayStartPrice);
    if (referenceIssue) {
      setError("Fix the configuration before running: " + referenceIssue);
      return;
    }
    const existing = requestFrom(draft);
    const request: ProductionArchiveBacktestBody = {
      dataset_id: selectedDataset.dataset_id,
      start: selectedRange.start,
      end: selectedRange.end,
      spec: {
        ...existing.spec,
        symbol: selectedDataset.symbol,
        market_type: "spot",
        initial_cash: draft.initialCash,
        n_trials: 1,
        data: { kind: "manifested_parquet", dataset_id: selectedDataset.dataset_id },
      },
      options: existing.options,
    };
    await startExperimentsJob(
      { run_kind: "production_archive", production_archive: request },
      "production",
    );
  }

  async function cancelExperiments(jobId: string) {
    if (!research.cancelExperimentsJob) return;
    const cancelled = await research.cancelExperimentsJob(jobId);
    setExperimentsJob(cancelled);
  }

  async function cancelPanelRobustness(jobId: string) {
    if (!research.cancelPanelRobustnessJob) return;
    const cancelled = await research.cancelPanelRobustnessJob(jobId);
    setPanelRobustnessJob(cancelled);
  }

  const selected = panel?.datasets.find((item) => item.symbol === selectedSymbol);
  const selectedBrowserDataset = experimentsBrowser?.datasets.find((item) => item.symbol === selectedSymbol);
  const selectedCatalogSymbol = catalog?.symbols.find((item) => item.symbol === selectedSymbol);
  const catalogOptions = catalog?.symbols
    .filter((item) => item.symbol.includes(symbolFilter.trim().toUpperCase()))
    .sort((left, right) => left.liquidity_rank - right.liquidity_rank)
    .map((item) => ({ symbol: item.symbol, display_order: item.liquidity_rank })) ?? [];
  const visibleSymbols = panel?.datasets
    .filter((item) => item.symbol.includes(symbolFilter.trim().toUpperCase()))
    .sort((left, right) => left.display_order - right.display_order) ?? [];
  const readySymbolSet = new Set(panel?.datasets.map((item) => item.symbol) ?? []);
  const baseSymbolOptions = visibleSymbols.length > 0 ? visibleSymbols : catalogOptions;
  // Guarantee the currently selected symbol always appears as an option — even if it is
  // an archive-pending catalog symbol filtered out by the "Find a symbol" text — so the
  // dropdown never silently displays a different symbol than what is actually selected.
  const selectedIsListed = baseSymbolOptions.some((item) => item.symbol === selectedSymbol);
  const selectedPendingCatalogEntry = selectedSymbol && !selectedIsListed
    ? catalog?.symbols.find((item) => item.symbol === selectedSymbol)
    : undefined;
  const symbolOptions = selectedPendingCatalogEntry
    ? [{ symbol: selectedPendingCatalogEntry.symbol, display_order: selectedPendingCatalogEntry.liquidity_rank }, ...baseSymbolOptions]
    : baseSymbolOptions;
  const readySymbolOptions = symbolOptions.filter((item) => readySymbolSet.has(item.symbol));
  const pendingSymbolOptions = symbolOptions.filter((item) => !readySymbolSet.has(item.symbol));
  const selectedRange = selected?.verified_ranges[selectedVerifiedRangeIndex]
    ?? selected?.verified_ranges[0];
  const replayBoundaryDetail = selected
    ? strictReplayBoundaryExplanation(selected.analysis_ranges, selected.verified_ranges)
    : null;
  const selectedRangeDays = selectedRange ? rangeDays(selectedRange.start, selectedRange.end) : 0;
  const selectedExpectedCandles = expectedCandleCount(selectedRange);
  const selectedReadiness = selectedBrowserDataset?.readiness
    ?? (selected?.verified_ranges.length ? "ready" : "blocked");
  const selectedTotalRows = selectedBrowserDataset?.total_rows ?? selected?.total_rows ?? 0;
  const totalLocalDatasets = panel?.datasets.length ?? 0;
  const verifiedRangeCount = selected?.verified_ranges.length ?? 0;
  const experimentsJobActive = activeExperimentsJob(experimentsJob);

  useEffect(() => {
    // Keep the co-located run feedback in view when a production submission starts
    // or reports a problem, so the operator sees that the click was received even
    // when the run button sits far below the top-of-page job/error surfaces.
    if (mode !== "production") return;
    if (!submittingExperiments && !(error && !experimentsJob)) return;
    experimentsFeedbackRef.current?.scrollIntoView?.({ behavior: "smooth", block: "center" });
  }, [submittingExperiments, error, experimentsJob, mode]);

  useEffect(() => {
    if (!selectedRange) return;
    const replayStartPrice = Number(selectedRange.start_open_price);
    if (!Number.isFinite(replayStartPrice) || replayStartPrice <= 0) return;
    setDraft((current) => {
      if (!current) return current;
      const anchored = anchorDraftToReplayStart(
        { ...current, symbol: selected?.symbol ?? current.symbol },
        replayStartPrice,
      );
      if (anchored.symbol === current.symbol
        && anchored.lower === current.lower
        && anchored.upper === current.upper) {
        return current;
      }
      return anchored;
    });
  }, [selected?.symbol, selectedRange?.start, selectedRange?.end, selectedRange?.start_open_price]);

  useEffect(() => {
    // Decision Insight ("Why this starting grid was suggested") must reflect the
    // operator's real production selection instead of a fixed BTCEUR/100 example.
    // Only recompute once a concrete, verified production dataset is selected — an
    // arbitrary synthetic-mode symbol string is not a valid seam request, and firing
    // before the production archive has resolved a real symbol would send an invalid
    // request. Synthetic mode keeps the original fixed illustrative BTCEUR/100 example.
    if (mode === "production" && !selected?.symbol) { setCanonicalAdaptive(undefined); return; }
    const symbolForSeam = mode === "production" ? selected!.symbol : "BTCEUR";
    const rawReplayStartPrice = mode === "production" && selectedRange
      ? Number(selectedRange.start_open_price)
      : NaN;
    const referencePrice = Number.isFinite(rawReplayStartPrice) && rawReplayStartPrice > 0
      ? rawReplayStartPrice
      : 100;
    let current = true;
    research.characterizeCanonicalAdaptive(canonicalAdaptiveRequestFor(symbolForSeam, referencePrice))
      .then((value) => current && setCanonicalAdaptive(value))
      .catch((reason: unknown) => current && setError(
        reason instanceof Error ? reason.message : "Canonical adaptive seam unavailable",
      ));
    return () => { current = false; };
  }, [research, mode, selected?.symbol, selectedRange?.start_open_price]);

  if (!draft || !configuration) {
    return <main className="workspace"><p>{error ?? "Loading canonical configuration…"}</p></main>;
  }

  if (view !== "experiments") {
    return <ResearchViewPanel view={view} run={run} research={research} configuration={configuration} draft={draft} researchJobs={researchJobs} researchJobBusy={researchJobBusy || !!activeResearchJobIds} onStartResearch={() => void startAdaptiveResearch()} onCancelResearch={(jobId) => void cancelAdaptiveResearch(jobId)} archiveJobs={archiveJobs} onStartArchive={(symbol) => void startArchiveSync(symbol)} onSelectDatasetForExperiments={handoffSelectedDataset} walkForwardEvidence={walkForwardEvidence} panelRobustnessEvidence={panelRobustnessEvidence} onWalkForwardEvidence={setWalkForwardEvidence} onPanelRobustnessEvidence={setPanelRobustnessEvidence} datasetIdentities={selected ? [selected.dataset_id] : []} mode={mode} selectedDataset={selected} selectedRange={selectedRange} panelRobustnessJob={panelRobustnessJob} onPanelRobustnessJob={setPanelRobustnessJob} onCancelPanelRobustness={(jobId) => void cancelPanelRobustness(jobId)} />;
  }

  const update = <K extends keyof Draft>(key: K, value: Draft[K]) => setDraft({ ...draft, [key]: value });
  const patch = (partial: Partial<Draft>) => setDraft({ ...draft, ...partial });
  const changeMode = (nextMode: ResearchMode) => {
    setMode(nextMode);
    setStage("setup");
  };
  const editSetup = () => {
    setStage("setup");
    window.scrollTo({ top: 0, behavior: "smooth" });
  };

  return (
    <main className="workspace">
      <div className="page-title">
        <div>
          <p className="eyebrow">Research · Experiments</p>
          <h1>Choose how you want to test the strategy</h1>
          <p>
            Start with one path at a time. Use verified EUR market history for reality-anchored replay, or switch to synthetic data when you want fast parameter experiments.
          </p>
        </div>
        <span className="scope">{mode === "production" ? "Production replay" : "Synthetic sandbox"}</span>
      </div>

      <ModeSelector mode={mode} onChange={changeMode} />
      <WorkflowSteps stage={stage} setupBlocked={mode === "production" && (!selected || !selectedRange)} />

      {stage === "setup" && <section className="run-dock setup-dock" aria-label="Setup guidance">
        <div><span className="eyebrow">Configure before running</span><strong>{mode === "production" ? `${selected?.symbol ?? draft.symbol} · ${selectedRangeDays || "—"} day verified replay` : `${draft.symbol} · ${draft.levels} rungs · seed ${draft.seed}`}</strong><small>{mode === "production" ? "Confirm the market, grid, costs, and safety settings below. The run action is at the end of the configuration." : "Adjust the synthetic scenario, grid, costs, and safety settings below. Submit only after reviewing the configuration."}</small></div>
      </section>}

      {error && <p className="error" role="alert">{error}</p>}
      {experimentsJob && (experimentsJobActive || stage !== "results") && (
        <ExperimentsJobCard job={experimentsJob} onCancel={() => void cancelExperiments(experimentsJob.id)} />
      )}

      {run && stage === "results" && (
        <section className="result-workspace" aria-labelledby="completed-experiment-heading">
          <div className="result-heading">
            <div>
              <p className="eyebrow">Completed experiment</p>
              <h2 id="completed-experiment-heading">Understand what this run means</h2>
              <p className="section-copy">Start with the verdict and headline metrics, then open the chart, explanation, and evidence that support them.</p>
            </div>
            <button type="button" onClick={editSetup}>Edit setup and run again</button>
          </div>
          <Results run={run} />
          {canonicalAdaptive && (
            <ExpandableInfo title="Show the starting-grid decision evidence" defaultOpen>
              <CanonicalAdaptiveCard presentation={canonicalAdaptive} reflectsCurrentSelection={mode === "production"} />
            </ExpandableInfo>
          )}
        </section>
      )}

      {mode === "production" ? (
        <>
        {stage === "setup" && <section className="focus-card" aria-labelledby="production-history-heading">
          <div className="result-heading">
            <div>
              <p className="eyebrow">Verified production replay</p>
              <h2 id="production-history-heading">Run over local EUR market history</h2>
              <p className="section-copy">
                Choose a verified local EUR dataset, keep the grid settings visible in the same section, then run an exact replay over stored production candles.
              </p>
            </div>
            <span className="scope">{panel ? `Archive ${panel.status.toUpperCase()}` : "Archive status loading…"}</span>
          </div>

          <div className="summary-grid">
            <article><span>Eligible EUR symbols</span><strong>{catalog?.symbols.length ?? "—"}</strong></article>
            <article><span>Local datasets ready</span><strong>{totalLocalDatasets}</strong></article>
            <article><span>Selected verified windows</span><strong>{verifiedRangeCount}</strong></article>
            <article><span>Estimated local storage</span><strong>{panel ? formatBytes(panel.preview.estimated_storage_bytes) : "—"}</strong></article>
          </div>

          <div className="production-controls friendly">
            <label>
              Find a symbol
              <input
                aria-label="Filter EUR symbols"
                value={symbolFilter}
                onChange={(event) => setSymbolFilter(event.currentTarget.value)}
                placeholder="BTC, ETH…"
              />
            </label>
            <label>
              EUR production symbol
              <select
                aria-label="EUR production symbol"
                value={selectedSymbol}
                onChange={(event) => selectProductionSymbol(event.currentTarget.value)}
              >
                {readySymbolOptions.length > 0 && (
                  <optgroup label="Ready locally">
                    {readySymbolOptions.map((item) => (
                      <option key={item.symbol} value={item.symbol}>
                        #{item.display_order} · {item.symbol}
                      </option>
                    ))}
                  </optgroup>
                )}
                {pendingSymbolOptions.length > 0 && (
                  <optgroup label="Needs synchronization">
                    {pendingSymbolOptions.map((item) => (
                      <option key={item.symbol} value={item.symbol}>
                        #{item.display_order} · {item.symbol} · local archive pending
                      </option>
                    ))}
                  </optgroup>
                )}
              </select>
            </label>
            <label>
              Verified local range
              <select
                aria-label="Verified local range"
                disabled={!selected || selected.verified_ranges.length === 0}
                value={String(selectedVerifiedRangeIndex)}
                onChange={(event) => selectVerifiedRange(Number(event.currentTarget.value))}
              >
                {selected?.verified_ranges.map((range, index) => (
                  <option key={`${range.start}-${range.end}`} value={String(index)}>
                    {rangeChipLabel(range)}
                  </option>
                )) ?? <option value="0">No verified local range</option>}
              </select>
            </label>
          </div>

          {selected && selectedRange && (
            <>
              <div className="selected-range-card">
                <div>
                  <span>Selected market</span>
                  <strong>{selected.symbol}</strong>
                  <p>{selectedReadiness.toUpperCase()} dataset · EUR quote asset · verified Spot production replay only.</p>
                </div>
                <div>
                  <span>What will run</span>
                  <strong>{selectedRangeDays} day replay</strong>
                  <p>{rangeLabel(selectedRange)} · {selectedExpectedCandles.toLocaleString("en-US")} expected candles</p>
                  <p className="field-help">
                    Longer verified ranges run longer; there is no fixed size cap on Experiments replays.
                  </p>
                </div>
                <div>
                  <span>Available locally</span>
                  <strong>{selectedTotalRows.toLocaleString("en-US")} verified 1m candles</strong>
                  <p>{selected.partitions.filter((item) => item.active).length.toLocaleString("en-US")} active monthly partitions · {formatBytes(selected.stored_bytes)} stored locally</p>
                </div>
              </div>
              {replayBoundaryDetail && (
                <p className="field-help">
                  {replayBoundaryDetail}
                </p>
              )}

              <ExpandableInfo title="Why this verified range is selectable" defaultOpen>
                <div className="insight-list">
                  <p><strong>Official archive availability:</strong> {selected.coverage.first_date} → {selected.coverage.last_date}</p>
                  <p><strong>Verified local range:</strong> {rangeLabel(selectedRange)}</p>
                  <p>{friendlyRangeExplanation(selectedRange)}</p>
                  <p><strong>Catalog snapshot:</strong> {catalog?.retrieved_at ? formatUtcDateTime(catalog.retrieved_at) : "Unavailable"}</p>
                  <p><strong>Safety note:</strong> production-history and synthetic scenarios remain separate. These EUR backtests read only verified local production partitions.</p>
                </div>
              </ExpandableInfo>
            </>
          )}

          <section id="strategy-settings" className="nested-panel" aria-labelledby="production-grid-settings-heading">
            <div className="result-heading">
              <div>
                <p className="eyebrow">Strategy settings</p>
                <h3 id="production-grid-settings-heading">Tune the grid for this replay</h3>
                <p className="section-copy">
                  These settings drive the backtest that will run over the selected verified production range.
                </p>
              </div>
            </div>
            <ProductionSetupGuidance
              draft={draft}
              selectedCatalogSymbol={selectedCatalogSymbol}
              selectedRange={selectedRange}
            />
            <StrategyFields configuration={configuration} draft={draft} update={update} patch={patch} mode="production" referencePrice={selectedRange ? Number(selectedRange.start_open_price) : undefined} />
            <div className="review">
              <div>
                <strong>Production replay summary</strong>
                <span>{selected?.symbol ?? draft.symbol} · {draft.levels} rung prices · {draft.spacing} spacing · {selectedRangeDays || "—"} day replay</span>
              </div>
              <button
                className="primary-cta"
                disabled={experimentsJobActive || submittingExperiments || !selectedRange}
                aria-busy={submittingExperiments || experimentsJobActive}
                aria-describedby="experiments-run-feedback"
                type="button"
                onClick={runProduction}
              >
                {submittingExperiments
                  ? "Starting backtest…"
                  : experimentsJobActive
                    ? "Job running…"
                    : "Run production-history backtest"}
              </button>
            </div>
            <div
              className="run-feedback"
              id="experiments-run-feedback"
              ref={experimentsFeedbackRef}
              role="status"
              aria-live="polite"
              aria-atomic="true"
            >
              {submittingExperiments ? (
                <div className="run-feedback-line pending">
                  <span className="run-spinner" aria-hidden="true" />
                  <span>Submitting the backtest to the backend and creating a durable job…</span>
                  <div className="job-progress indeterminate"><div /></div>
                </div>
              ) : error && mode === "production" ? (
                <div className="run-feedback-line failed">
                  <strong>Could not start the backtest.</strong> <span>{error}</span>
                </div>
              ) : experimentsJob && experimentsJobActive ? (
                <div className="run-feedback-line running">
                  <div className="run-feedback-status">
                    <strong>Job {experimentsJob.status}</strong>
                    <span>{experimentsJob.phase} phase · {experimentsJob.progress}% · {experimentsJob.elapsed_seconds}s elapsed · id {experimentsJob.id.slice(0, 8)}…</span>
                  </div>
                  <div className="job-progress"><div style={{ width: `${experimentsJob.progress}%` }} /></div>
                  <div className="run-feedback-actions">
                    <button
                      type="button"
                      className="ghost"
                      onClick={() => document.getElementById(`experiments-job-${experimentsJob.id}`)?.scrollIntoView?.({ behavior: "smooth", block: "center" })}
                    >
                      View full job details or cancel
                    </button>
                  </div>
                </div>
              ) : experimentsJob && experimentsJob.status === "COMPLETED" ? (
                <div className="run-feedback-line done">
                  <strong>Backtest complete.</strong> <span>Results are shown above; scroll up to review the outcome.</span>
                </div>
              ) : experimentsJob && (experimentsJob.status === "FAILED" || experimentsJob.status === "CANCELLED") ? (
                <div className="run-feedback-line failed">
                  <strong>Job {experimentsJob.status.toLowerCase()}.</strong> <span>{experimentsJob.error ?? "You can adjust the configuration and run again."}</span>
                </div>
              ) : !selectedRange ? (
                <p className="field-help">Select a verified local range above to enable the run.</p>
              ) : (
                <p className="field-help">Ready to run. Progress and any errors appear here after you click.</p>
              )}
            </div>
          </section>

          {canonicalAdaptive && (
            <ExpandableInfo title="See why the system suggests a certain starting grid">
              <CanonicalAdaptiveCard presentation={canonicalAdaptive} reflectsCurrentSelection />
            </ExpandableInfo>
          )}

          {!selected && catalog && (
            <div className="archive-empty-state" role="status">
              {selectedSymbol && totalLocalDatasets > 0 ? (
                <p>
                  <strong>{selectedSymbol} isn&apos;t downloaded locally yet.</strong> Your selection is kept
                  as {selectedSymbol} — nothing below reflects a different symbol — but a verified replay
                  can&apos;t run until this symbol&apos;s local archive is synchronized.
                </p>
              ) : (
                <p><strong>Official catalog loaded:</strong> {catalog.symbols.length} EUR symbols are available, but no verified local dataset is synchronized yet.</p>
              )}
              <div className="action-row">
                {selectedSymbol && totalLocalDatasets > 0 && (
                  <button disabled={panelBusy || experimentsJobActive || catalogBusy} type="button" onClick={() => void startArchiveSync(selectedSymbol)}>
                    {`Synchronize ${selectedSymbol}`}
                  </button>
                )}
                <button disabled={catalogBusy || experimentsJobActive} type="button" onClick={refreshCatalog}>
                  {catalogBusy ? "Refreshing…" : "Refresh official market list"}
                </button>
                <button disabled={panelBusy || experimentsJobActive || catalogBusy} type="button" onClick={refreshPanel}>
                  {panelBusy ? "Refreshing…" : "Refresh local archive status"}
                </button>
                <button disabled={panelBusy || experimentsJobActive || catalogBusy} type="button" onClick={synchronizePanel}>
                  {experimentsJobActive ? "Job running…" : "Synchronize local archive"}
                </button>
              </div>
              <p>No verified local range is available until the archive is synchronized.</p>
            </div>
          )}

          {selected && (
            <>
              <ExpandableInfo title="Show selected symbol details">
                <div className="symbol-detail-grid">
                  <article><span>Liquidity rank</span><strong>#{selected.display_order}</strong></article>
                  <article><span>Coverage</span><strong>{selected.coverage.first_date} → {selected.coverage.last_date}</strong></article>
                  <article><span>Pending months</span><strong>{selected.pending_partition_months.length === 0 ? "None" : selected.pending_partition_months.length}</strong></article>
                  <article><span>Verified windows</span><strong>{selected.verified_ranges.length}</strong></article>
                </div>
              </ExpandableInfo>

              <ExpandableInfo title="Show archive maintenance and technical evidence">
                <div className="action-row">
                  <button disabled={catalogBusy || experimentsJobActive} type="button" onClick={refreshCatalog}>
                    {catalogBusy ? "Refreshing…" : "Refresh official market list"}
                  </button>
                  <button disabled={panelBusy || experimentsJobActive || catalogBusy} type="button" onClick={refreshPanel}>
                    {panelBusy ? "Refreshing…" : "Refresh local archive status"}
                  </button>
                  <button disabled={panelBusy || experimentsJobActive || catalogBusy} type="button" onClick={synchronizePanel}>
                    {experimentsJobActive ? "Job running…" : "Synchronize local archive"}
                  </button>
                </div>
                <div className="production-provenance">
                  {catalog && <>
                    <span>Catalog identity</span>
                    <IdentityValue value={catalog.catalog_id} />
                  </>}
                  <span>Archive identity</span>
                  <IdentityValue value={panel?.archive_id ?? ""} />
                  <span>Dataset identity</span>
                  <IdentityValue value={selected.dataset_id} />
                  <span>Latest partition identities</span>
                  <code>{selected.partitions.filter((item) => item.active).slice(-3).map((partition) => partition.partition_id).join(", ")}</code>
                  <div><strong>Acquisition preview</strong><span>{panel?.preview.pending_partitions ?? 0} pending partitions · {panel ? formatBytes(panel.preview.estimated_download_bytes) : "—"} estimated download</span></div>
                  {(panel?.blocking_reasons.length ?? 0) > 0 && <div><strong>Blocked admissions</strong><span>{panel?.blocking_reasons.join("; ")}</span></div>}
                  <div><strong>Symbol panel</strong><span>{panel?.datasets.map((dataset) => `#${dataset.display_order} ${dataset.symbol}`).join(" · ")}</span></div>
                </div>
              </ExpandableInfo>
            </>
          )}
        </section>}
        {false && <section className="production-data" aria-labelledby="adaptive-research-heading">
          <div className="result-heading"><div><p className="eyebrow">Ticket 15 · resumable execution</p><h2 id="adaptive-research-heading">Run adaptive research outside the browser</h2><p>The local service owns execution and SQLite checkpoints. Close this browser, reopen Studio, and reconnect to the same job identity and sealed evidence.</p></div><span className="scope">NO TRADING AUTHORITY</span></div>
          <p className="job-note">This inventory grid is net-long base exposure. The 250 USDT Azure MVP is a validation/learning vehicle, not infrastructure-net-profitable operation.</p>
          <button type="button" disabled={researchJobBusy} onClick={startAdaptiveResearch}>{researchJobBusy ? "Research running…" : "Start adaptive research job"}</button>
          {researchJobs.map((job) => <ResearchJobCard key={job.id} job={job} onCancel={() => cancelAdaptiveResearch(job.id)} />)}
        </section>}
        </>
      ) : (
        stage === "setup" ? <form onSubmit={submit} className="focus-card" aria-labelledby="synthetic-heading">
          <div className="result-heading">
            <div>
              <p className="eyebrow">Quick synthetic sandbox</p>
              <h2 id="synthetic-heading">Try the strategy with fast synthetic data</h2>
              <p className="section-copy">
                This is the fastest way to experiment with ranges, spacing, and fees before you spend time on verified production history.
              </p>
            </div>
            <span className="scope">Fast iteration</span>
          </div>

          <ExpandableInfo title="When should I use the synthetic sandbox?" defaultOpen>
            <div className="insight-list">
              <p>Use it to compare parameter ideas quickly.</p>
              <p>Do not treat it as venue proof or profitability proof.</p>
              <p>When you want a reality-anchored replay, switch back to production replay above.</p>
            </div>
          </ExpandableInfo>

          <StrategyFields configuration={configuration} draft={draft} update={update} patch={patch} mode="synthetic" />

          {canonicalAdaptive && (
            <ExpandableInfo title="See why the system suggests a certain starting grid">
              <CanonicalAdaptiveCard presentation={canonicalAdaptive} reflectsCurrentSelection={false} />
            </ExpandableInfo>
          )}

          {error && <p className="error" role="alert">{error}</p>}

          <div className="review">
            <div>
              <strong>Synthetic submission summary</strong>
              <span>{draft.symbol} · {draft.levels} rung prices · {draft.spacing} spacing · seed {draft.seed}</span>
            </div>
            <button disabled={experimentsJobActive} type="submit">{experimentsJobActive ? "Job running…" : "Run synthetic backtest"}</button>
          </div>

        </form> : null
      )}
    </main>
  );
}

function OperationsWorkspace({ research, view }: { research: ResearchPort; view: OperationsView }) {
  const [presentation, setPresentation] = useState<SafetyPosturePresentation>();
  const [controls, setControls] = useState<OperatorControlsPresentation>();
  const [error, setError] = useState<string>();

  useEffect(() => {
    let current = true;
    research.getSafetyPosture()
      .then((value) => current && setPresentation(value))
      .catch((reason: unknown) => current && setError(
        reason instanceof Error ? reason.message : "Safety posture unavailable",
      ));
    research.getOperatorControls()
      .then((value) => current && setControls(value))
      .catch((reason: unknown) => current && setError(
        reason instanceof Error ? reason.message : "Operator controls unavailable",
      ));
    return () => { current = false; };
  }, [research]);

  const commandCards = controls ? [
    {
      title: "Pause",
      summary: `${controls.pause.availability} · ${controls.pause.idempotent ? "idempotent" : "non-idempotent"}`,
      details: [
        `Confirmation required: ${controls.pause.confirmation_required ? "yes" : "no"}`,
        `Preempts pending activation: ${controls.pause.preempts_pending_activation ? "yes" : "no"}`,
        `Cancels ${controls.pause.cancel_obligation_ids.length} obligations and retains ${controls.pause.retained_obligation_ids.length}`,
      ],
    },
    {
      title: "Resume",
      summary: `${controls.resume.availability} · ${controls.resume.posture}`,
      details: [
        `Confirmation required: ${controls.resume.confirmation_required ? "yes" : "no"}`,
        `Failed gates: ${controls.resume.gates.filter((gate) => gate.outcome === "FAILED").map((gate) => gate.name).join(" · ")}`,
        `Reason codes: ${controls.resume.reason_codes.join(" · ")}`,
      ],
    },
    {
      title: "Operator Stop",
      summary: `${controls.operator_stop.availability} · disposition ${controls.operator_stop.selected_disposition ?? "required"}`,
      details: [
        `Late fills admitted: ${controls.operator_stop.late_fill_ids.length}`,
        `Available dispositions: ${controls.operator_stop.available_dispositions.join(" · ") || "none"}`,
        `Inventory basis: ${controls.inventory_basis.quantity.value} ${controls.inventory_basis.base_asset}`,
      ],
    },
    {
      title: "Emergency Stop",
      summary: `${controls.emergency_stop.availability} · ${controls.emergency_stop.idempotent ? "idempotent" : "non-idempotent"}`,
      details: [
        `Environment bound: ${controls.emergency_stop.environment_bound ? "yes" : "no"}`,
        `Blocks new epoch placement: ${controls.emergency_stop.blocks_new_epoch_placement ? "yes" : "no"}`,
        `Admission order preserved: ${controls.emergency_stop.admission_order_preserved ? "yes" : "no"}`,
      ],
    },
  ] : [];

  const page = view === "command-center"
    ? <section className="production-data" aria-labelledby="command-canvas-heading">
      <div className="result-heading">
        <div><p className="eyebrow">Operations · Command Center</p><h1 id="command-canvas-heading">Command canvas</h1></div>
        <span className="scope">{presentation?.safety.posture ?? "WAITING"}</span>
      </div>
      <p>Canonical facts stay read-only here. The command canvas shows command identities, consequences, and outcomes without queueing or dispatching anything from the browser.</p>
      <div className="boundary"><strong>GATEWAY NOT CONFIGURED</strong><span>COMMAND AUTHORITY UNAVAILABLE</span><span>No commands are cached or queued by this browser.</span></div>
      {controls && <div className="summary-grid">{commandCards.map((card) => <article key={card.title}><span>{card.title}</span><strong>{card.summary}</strong><p>{card.details.join(" · ")}</p></article>)}</div>}
      {presentation && <div className="production-provenance">
        <div><strong>Safety fingerprint</strong><code>{presentation.fingerprint}</code></div>
        <div><strong>Active epoch</strong><span>{controls?.projection.active_epoch_id ?? "—"}</span></div>
        <div><strong>Proposed epoch</strong><span>{controls?.projection.proposed_epoch_id ?? "none"}</span></div>
        <div><strong>Inventory basis</strong><span>{controls ? `${controls.inventory_basis.quantity.value} ${controls.inventory_basis.base_asset} · ${controls.inventory_basis.source}` : "—"}</span></div>
        <div><strong>Trade obligations</strong><span>{controls ? `${controls.pause.cancel_obligation_ids.length} pause cancels · ${controls.resume.gates.length} resume gates · ${controls.operator_stop.late_fill_ids.length} late fills` : "—"}</span></div>
        <div><strong>Capital evidence</strong><span>{presentation.capital.committed_principal.value} / {presentation.capital.capital_envelope.value} quote committed · {presentation.capital.fee_reserve.value} fee reserve</span></div>
        <div><strong>Freshness</strong><span>{presentation.freshness.map((item) => `${item.evidence_class}: ${item.condition}`).join(" · ")}</span></div>
      </div>}
      {presentation && <section className="production-data" aria-labelledby="safety-posture-heading">
        <div className="result-heading">
          <div><p className="eyebrow">Canonical overlay</p><h2 id="safety-posture-heading">Safety and venue evidence</h2></div>
          <span className="scope">{presentation.safety.posture}</span>
        </div>
        <div className="production-provenance">
          <span>Deterministic safety fingerprint</span><code>{presentation.fingerprint}</code>
          <div><strong>Grid lifecycle</strong><span>{presentation.lifecycle.grid_lifecycle}</span></div>
          <div><strong>Adaptation state</strong><span>{presentation.lifecycle.adaptation_state}</span></div>
          <div><strong>Epoch transition</strong><span>{presentation.lifecycle.epoch_transition_state}</span></div>
          <div><strong>Runtime lifecycle</strong><span>{presentation.lifecycle.runtime_lifecycle}</span></div>
          <div><strong>Safety posture</strong><span>{presentation.safety.posture}</span></div>
          <div><strong>Freshness</strong><span>{presentation.freshness.map((item) => `${item.evidence_class}: ${item.condition}`).join(" · ")}</span></div>
          <div><strong>Reconciliation</strong><span>{presentation.lifecycle.reconciliation_state}</span></div>
          <div><strong>Venue condition</strong><span>{presentation.venue.condition} · evidence preserved as {presentation.venue.evidence_id}</span></div>
          {presentation.venue.wind_down_deadline && <div><strong>Wind-down deadline</strong><span>{new Date(presentation.venue.wind_down_deadline).toISOString()}</span></div>}
          <div><strong>Allowed command classes</strong><span>{presentation.safety.allowed_command_classes.join(" · ")}</span></div>
          <div><strong>Clock evidence</strong><span>{presentation.safety.clock_offset.value}s offset · {presentation.safety.scheduling_delay.value}s scheduling delay · {presentation.safety.round_trip_latency.value}s observation round trip</span></div>
          <div><strong>Capital evidence</strong><span>{presentation.capital.committed_principal.value} / {presentation.capital.capital_envelope.value} quote committed · {presentation.capital.fee_reserve.value} fee reserve</span></div>
        </div>
      </section>}
      {controls && <section className="production-data" aria-labelledby="operator-controls-heading">
        <div className="result-heading">
          <div><p className="eyebrow">Canonical operator lifecycle</p><h2 id="operator-controls-heading">Operate controls and terminal disposal</h2></div>
          <span className="scope">{controls.projection.transition_state}</span>
        </div>
        <div className="production-provenance">
          <span>Deterministic control fingerprint</span><code>{controls.fingerprint}</code>
          <div><strong>Active epoch</strong><span>{controls.projection.active_epoch_id}</span></div>
          <div><strong>Proposed epoch</strong><span>{controls.projection.proposed_epoch_id ?? "none"}</span></div>
          <div><strong>Posture</strong><span>{controls.projection.posture}</span></div>
          <div><strong>Inventory basis</strong><span>{controls.inventory_basis.quantity.value} {controls.inventory_basis.base_asset} · {controls.inventory_basis.source}</span></div>
          <div><strong>Pause</strong><span>{controls.pause.availability} · cancel {controls.pause.cancel_obligation_ids.length} obligations · retain {controls.pause.retained_obligation_ids.length}</span></div>
          <div><strong>Resume</strong><span>{controls.resume.availability} · {controls.resume.gates.filter((gate) => gate.outcome === "FAILED").map((gate) => gate.name).join(" · ")}</span></div>
          <div><strong>Operator Stop</strong><span>{controls.operator_stop.availability} · {controls.operator_stop.selected_disposition ?? "DISPOSITION REQUIRED"} · {controls.operator_stop.late_fill_ids.length} late fills admitted</span></div>
          <div><strong>Emergency Stop</strong><span>{controls.emergency_stop.availability} · {controls.emergency_stop.idempotent ? "IDEMPOTENT" : "NON-IDEMPOTENT"} · {controls.emergency_stop.environment_bound ? "ENVIRONMENT-BOUND" : "UNSCOPED"}</span></div>
          <div><strong>Terminal trigger</strong><span>{controls.terminal.trigger} · {controls.terminal.state}</span></div>
          <div><strong>Terminal disposal waves</strong><span>{controls.terminal.waves.map((wave) => `W${wave.wave} ${wave.order_type} ${wave.outcome}`).join(" · ")}</span></div>
          <div><strong>Golden replay cases</strong><span>{controls.terminal.golden_replay_cases.map((item) => item.case_name).join(" · ")}</span></div>
        </div>
      </section>}
      <details className="technical-details">
        <summary>Contextual learning</summary>
        <div className="production-provenance">
          <div><strong>Base asset</strong><span>{controls ? controls.inventory_basis.base_asset : "—"}</span></div>
          <div><strong>Quote asset</strong><span>{presentation?.capital.capital_envelope.kind === "quote_quantity" ? "quote asset" : "—"}</span></div>
          <div><strong>Reconciliation</strong><span>{presentation?.lifecycle.reconciliation_state ?? "—"}</span></div>
          <div><strong>Allowed command classes</strong><span>{presentation?.safety.allowed_command_classes.join(" · ") ?? "—"}</span></div>
        </div>
      </details>
    </section>
    : view === "qualification"
      ? <section className="production-data" aria-labelledby="qualification-heading">
        <div className="result-heading">
          <div><p className="eyebrow">Operations · Qualification</p><h1 id="qualification-heading">Paper and Testnet qualification</h1></div>
          <span className="scope">{presentation?.lifecycle.runtime_lifecycle ?? "WAITING"}</span>
        </div>
        <p>Paper and Testnet stay separate even when they are reviewed side by side. This view summarizes the current paper runtime and fails closed for the Testnet path until a dedicated adapter is qualified.</p>
        <div className="summary-grid">
          <article>
            <span>Paper qualification</span>
            <strong>{presentation?.safety.posture ?? "UNKNOWN"}</strong>
            <p>{presentation ? `${presentation.lifecycle.grid_lifecycle} grid · ${presentation.lifecycle.reconciliation_state} inventory · ${presentation.safety.allowed_command_classes.join(" · ")}` : "Waiting for canonical safety facts."}</p>
          </article>
          <article>
            <span>Testnet qualification</span>
            <strong>BLOCKED</strong>
            <p>Ticket 27 has not yet admitted a separate Testnet runtime. The browser only shows the summary slot and does not invent venue authority.</p>
          </article>
        </div>
        {controls && <div className="production-provenance">
          <div><strong>Paper ledger</strong><span>{controls.inventory_basis.source} · {controls.inventory_basis.basis_id}</span></div>
          <div><strong>Paper clock</strong><span>{presentation ? `${presentation.safety.clock_offset.value}s offset · ${presentation.safety.round_trip_latency.value}s round trip` : "—"}</span></div>
          <div><strong>Paper controls</strong><span>{controls.projection.transition_state} · {controls.pause.availability} · {controls.resume.availability}</span></div>
          <div><strong>Testnet controls</strong><span>Not admitted; distinct control path required.</span></div>
        </div>}
      </section>
      : view === "reconciliation"
        ? <section className="production-data" aria-labelledby="reconciliation-heading">
          <div className="result-heading">
            <div><p className="eyebrow">Operations · Reconciliation</p><h1 id="reconciliation-heading">Reconciliation cases</h1></div>
            <span className="scope">{presentation?.lifecycle.reconciliation_state ?? "WAITING"}</span>
          </div>
          <p>Reconciliation stays evidence-first: each case shows the expected gate, the observed outcome, the repair reason, and the current authoritative inventory basis.</p>
          {controls && <div className="summary-grid">
            {controls.resume.gates.map((gate) => <article key={gate.name}><span>{gate.name}</span><strong>{gate.outcome}</strong><p>Expected: reconcile authority and evidence. Observed: {gate.reason}. Repair: retry through the canonical command path.</p></article>)}
          </div>}
          {controls && <div className="production-provenance">
            <div><strong>Authoritative inventory</strong><span>{controls.inventory_basis.quantity.value} {controls.inventory_basis.base_asset} · {controls.inventory_basis.source}</span></div>
            <div><strong>Reconciliation state</strong><span>{presentation?.lifecycle.reconciliation_state ?? "—"}</span></div>
            <div><strong>Admission order</strong><span>{controls.pause.admission_order_preserved ? "preserved" : "not preserved"}</span></div>
            <div><strong>Late fills</strong><span>{controls.operator_stop.late_fill_ids.length} admitted</span></div>
          </div>}
        </section>
        : view === "incidents"
          ? <section className="production-data" aria-labelledby="incidents-heading">
            <div className="result-heading">
              <div><p className="eyebrow">Operations · Incidents</p><h1 id="incidents-heading">Operational incidents</h1></div>
              <span className="scope">{presentation?.venue.condition ?? "WAITING"}</span>
            </div>
            <p>Incidents are written as evidence objects, not badges. The page keeps trigger, occurrences, expected facts, observed facts, repairs, deadlines, resolution, and review visible.</p>
            {presentation && controls && <div className="summary-grid">
              <article>
                <span>Venue trigger</span>
                <strong>{presentation.venue.condition}</strong>
                <p>Occurrences: {presentation.freshness.length} freshness classes. Deadline: {presentation.venue.wind_down_deadline ? new Date(presentation.venue.wind_down_deadline).toISOString() : "none"}. Resolution: {presentation.lifecycle.reconciliation_state}.</p>
              </article>
              <article>
                <span>Command-path incident</span>
                <strong>{controls.resume.gates.filter((gate) => gate.outcome === "FAILED").length} failed gates</strong>
                <p>Expected: authenticated command authority. Observed: {controls.resume.reason_codes.join(" · ")}. Repair: maintain read-only status until the command path is admitted.</p>
              </article>
            </div>}
            {presentation && <div className="production-provenance">
              <div><strong>Expected facts</strong><span>{presentation.safety.reason_codes.join(" · ")}</span></div>
              <div><strong>Observed facts</strong><span>{presentation.safety.posture} · {presentation.lifecycle.runtime_lifecycle}</span></div>
              <div><strong>Review</strong><span>Continue audit on the current canonical evidence only.</span></div>
            </div>}
          </section>
          : <section className="production-data" aria-labelledby="evidence-audit-heading">
            <div className="result-heading">
              <div><p className="eyebrow">Operations · Evidence & Audit</p><h1 id="evidence-audit-heading">Contextual explanations</h1></div>
              <span className="scope">LEARNING</span>
            </div>
            <p>Contextual explanations stay attached to the exact values already admitted into the runtime views. They explain the terms without changing authority.</p>
            <div className="summary-grid">
              <article><span>Base asset</span><strong>{controls?.inventory_basis.base_asset ?? "—"}</strong><p>The authoritative inventory is measured in the base asset held by the current runtime.</p></article>
              <article><span>Quote asset</span><strong>{presentation?.capital.capital_envelope.kind === "quote_quantity" ? "quote asset" : "—"}</strong><p>Capital, reserves, and commitments are expressed in the quote asset envelope.</p></article>
              <article><span>Inventory basis</span><strong>{controls?.inventory_basis.source ?? "—"}</strong><p>Reconciliation-ledger inventory is the operator-visible basis for command consequences.</p></article>
              <article><span>Allowed commands</span><strong>{presentation?.safety.allowed_command_classes.length ?? 0}</strong><p>Only the admitted command classes appear here; the browser never upgrades them into dispatch authority.</p></article>
            </div>
          </section>;

  return <main className="workspace empty">
    <p className="eyebrow">Operations · {view === "command-center" ? "Command Center" : view === "qualification" ? "Qualification" : view === "reconciliation" ? "Reconciliation" : view === "incidents" ? "Incidents" : "Evidence & Audit"}</p>
    {error && <p className="error" role="alert">{error}</p>}
    {page}
  </main>;
}

export function App({ research }: { research: ResearchPort }) {
  const initialRoute = routeFromHash(window.location.hash);
  const [workspace, setWorkspace] = useState<Workspace>(initialRoute.workspace);
  const [researchView, setResearchView] = useState<ResearchView>(initialRoute.researchView);
  const [operationsView, setOperationsView] = useState<OperationsView>(initialRoute.operationsView);
  const [projectId, setProjectId] = useState<string | undefined>(initialRoute.projectId);
  const [projectStep, setProjectStep] = useState<ProjectStep | undefined>(initialRoute.projectStep);
  useEffect(() => {
    const onHashChange = () => {
      const route = routeFromHash(window.location.hash);
      setWorkspace(route.workspace);
      setResearchView(route.researchView);
      setOperationsView(route.operationsView);
      setProjectId(route.projectId);
      setProjectStep(route.projectStep);
    };
    window.addEventListener("hashchange", onHashChange);
    return () => window.removeEventListener("hashchange", onHashChange);
  }, []);
  const researchContent = researchView === "projects"
    ? <ResearchProjectShell research={research} projectId={projectId} projectStep={projectStep} />
    : <ResearchWorkspace research={research} view={researchView} />;
  return <div className="shell"><a className="skip-link" href="#main-content">Skip to content</a><aside><div className="brand"><span>GRIDLAB</span><strong>Operator Studio</strong></div><div className="workspace-switch"><button aria-label="Research workspace" aria-pressed={workspace === "research"} className={workspace === "research" ? "selected" : ""} onClick={() => setWorkspace("research")}>Research</button><button aria-label="Operations workspace" aria-pressed={workspace === "operations"} className={workspace === "operations" ? "selected" : ""} onClick={() => setWorkspace("operations")}>Operations</button></div><Navigation workspace={workspace} researchView={researchView} operationsView={operationsView} /></aside><div className="main" id="main-content" tabIndex={-1}><AuthorityHeader workspace={workspace} />{workspace === "research" ? researchContent : <OperationsWorkspace research={research} view={operationsView} />}</div></div>;
}

function ArchiveSyncJobCard({ job }: { job: ArchiveSyncJob }) {
  const label = job.scope === "all" ? "All EUR symbols" : job.symbol ?? "Selected symbol";
  const admitted = Math.max(job.completed_partitions - job.failed_partitions, 0);
  const terminal = job.status === "COMPLETED" || job.status === "FAILED";
  const resultSummary = job.status === "COMPLETED" && job.completed_partitions === 0
    ? "Archive already up to date."
    : `${job.completed_partitions.toLocaleString("en-US")} processed · ${admitted.toLocaleString("en-US")} admitted · ${job.failed_partitions.toLocaleString("en-US")} failed`;
  return <article className="archive-job-card">
    <div className="result-heading"><div><p className="eyebrow">History download</p><h3>{label} · {job.status}</h3></div><span className="scope">{terminal ? job.status : `${job.progress}%`}</span></div>
    <div className="job-progress"><div style={{ width: `${job.progress}%` }} /></div>
    <p>{resultSummary}</p>
    <p className="field-help">{job.phase.toLowerCase().replaceAll("_", " ")}</p>
    {job.failed_partitions > 0 && <p className="error" role="alert">{job.failed_partitions} partition(s) failed validation.</p>}
    {job.error && <p className="error" role="alert">{job.error}</p>}
  </article>;
}
