import { useEffect, useMemo, useState, type CSSProperties } from "react";

import type {
  GridLabBlockedPostureInterval,
  GridLabEpochEvidence,
  GridLabIndicatorSnapshotEvidence,
  GridLabRunEvidence,
} from "../research/port";

type TrendPoint = {
  barIndex: number;
  close: number;
  fastEma?: number | null;
  slowEma?: number | null;
  rsi?: number | null;
  adx?: number | null;
  atr?: number | null;
  atrPct?: number | null;
  volatilityPercentile?: number | null;
  state: GridLabIndicatorSnapshotEvidence["state"];
};

const STATE_COLORS: Record<GridLabIndicatorSnapshotEvidence["state"], string> = {
  RANGE_NORMAL: "#5ee6b2",
  RANGE_HIGH_VOLATILITY: "#f0b90b",
  TREND_UP: "#8bc4ff",
  TREND_DOWN: "#ff8190",
  UNCERTAIN: "#9daec3",
};

function formatMoney(value: number, quoteAsset: string): string {
  return `${new Intl.NumberFormat("en-US", {
    minimumFractionDigits: 2,
    maximumFractionDigits: 2,
  }).format(value)} ${quoteAsset}`;
}

function formatNumber(value: number | null | undefined, digits = 2): string {
  if (value === null || value === undefined || Number.isNaN(value)) return "—";
  return new Intl.NumberFormat("en-US", {
    minimumFractionDigits: digits,
    maximumFractionDigits: digits,
  }).format(value);
}

function formatPercent(value: number | null | undefined, digits = 2): string {
  if (value === null || value === undefined || Number.isNaN(value)) return "—";
  return `${value >= 0 ? "+" : ""}${value.toFixed(digits)}%`;
}

function formatMaybeText(value: unknown): string {
  return typeof value === "string" && value.trim() ? value : "—";
}

function hasTransitionStatus(epoch: GridLabEpochEvidence): boolean {
  return epoch.status !== null && epoch.status !== undefined;
}

function buildTrendPoints(evidence?: GridLabRunEvidence): TrendPoint[] {
  const snapshots = evidence?.engine.indicator_snapshots;
  if (!snapshots) return [];
  if (Array.isArray(snapshots)) {
    return snapshots
      .filter((snapshot) => snapshot.close !== null && snapshot.close !== undefined)
      .map((snapshot) => ({
        barIndex: snapshot.bar_index,
        close: snapshot.close as number,
        fastEma: snapshot.fast_ema,
        slowEma: snapshot.slow_ema,
        rsi: snapshot.rsi,
        adx: snapshot.adx,
        atr: snapshot.atr,
        atrPct: snapshot.atr_pct,
        volatilityPercentile: snapshot.volatility_percentile,
        state: snapshot.state,
      }));
  }
  return (snapshots.chunks ?? []).flatMap((chunk) => {
    const columns = chunk.columns;
    const constantColumns = chunk.constant_columns ?? {};
    const count = columns.bar_index?.length ?? 1;
    const valueAt = (field: string, index: number): unknown => {
      const values = columns[field];
      return values ? values[index] : constantColumns[field];
    };
    const points: Array<TrendPoint | null> = Array.from({ length: count }, (_, index): TrendPoint | null => {
      const close = valueAt("close", index);
      if (typeof close !== "number") return null;
      return {
        barIndex: valueAt("bar_index", index) as number,
        close,
        fastEma: valueAt("fast_ema", index) as number | null | undefined,
        slowEma: valueAt("slow_ema", index) as number | null | undefined,
        rsi: valueAt("rsi", index) as number | null | undefined,
        adx: valueAt("adx", index) as number | null | undefined,
        atr: valueAt("atr", index) as number | null | undefined,
        atrPct: valueAt("atr_pct", index) as number | null | undefined,
        volatilityPercentile: valueAt("volatility_percentile", index) as number | null | undefined,
        state: valueAt("state", index) as GridLabIndicatorSnapshotEvidence["state"],
      };
    });
    return points.filter((point): point is TrendPoint => point !== null);
  });
}

function buildPath(values: Array<number | null | undefined>, width: number, height: number): string {
  const points = values
    .map((value, index) => ({ value, index }))
    .filter((point): point is { value: number; index: number } => Number.isFinite(point.value));
  if (!points.length) return "";
  const finite = points.map((point) => point.value);
  const min = Math.min(...finite);
  const max = Math.max(...finite);
  const span = max - min || 1;
  return points
    .map((point) => {
      const x = points.length === 1 ? width / 2 : (point.index / (points.length - 1)) * width;
      const y = height - ((point.value - min) / span) * height;
      return `${x.toFixed(1)},${y.toFixed(1)}`;
    })
    .join(" ");
}

function metricChart({
  title,
  series,
  accent = "#f0b90b",
  subtitle,
}: {
  title: string;
  series: Array<number | null | undefined>;
  accent?: string;
  subtitle?: string;
}) {
  const width = 1000;
  const height = 190;
  const points = buildPath(series, width, height);
  const values = series.filter((value): value is number => Number.isFinite(value));
  const minimum = values.length ? Math.min(...values) : null;
  const maximum = values.length ? Math.max(...values) : null;
  return (
    <article className="professional-chart">
      <div className="chart-title">
        <strong>{title}</strong>
        <span>{subtitle ?? `${formatNumber(minimum)} → ${formatNumber(maximum)}`}</span>
      </div>
      <svg aria-label={title} className="analysis-chart" role="img" viewBox={`0 0 ${width} ${height}`} preserveAspectRatio="none">
        <line x1="0" y1="0" x2={width} y2="0" />
        <line x1="0" y1={height / 2} x2={width} y2={height / 2} />
        <line x1="0" y1={height} x2={width} y2={height} />
        {points ? <polyline points={points} fill="none" stroke={accent} strokeWidth="4" /> : null}
      </svg>
    </article>
  );
}

function incompleteEvidenceMessage(evidence: GridLabRunEvidence): string | null {
  const sections = evidence.provenance.unverified_sections ?? [];
  if (!evidence.provenance.computed && sections.length === 0) {
    return "Backend evidence is incomplete.";
  }
  if (!evidence.provenance.computed || sections.length > 0) {
    return `Evidence is incomplete: ${sections.length > 0 ? sections.join(", ") : "backend computation did not finish."}`;
  }
  return null;
}

function transitionLabel(epoch: GridLabEpochEvidence): string {
  const barIndex = epoch.activation_bar_index ?? epoch.bar_index ?? epoch.epoch_index;
  return `${epoch.status ?? "unlabelled"} · bar ${barIndex}`;
}

function summarizeEpochs(
  evidence: GridLabRunEvidence,
  transitionRecords: GridLabEpochEvidence[],
  blockedPostures: GridLabBlockedPostureInterval[],
) {
  const activated = transitionRecords.filter((epoch) => epoch.status === "activated" && epoch.activation_bar_index !== null);
  const blocked = blockedPostures.length > 0
    ? blockedPostures
    : evidence.epochs.filter((epoch) => epoch.status === "blocked");
  const failed = transitionRecords.filter((epoch) => epoch.status === "failed");
  const activationBars = activated
    .map((epoch) => epoch.activation_bar_index)
    .filter((value): value is number => value !== null)
    .sort((left, right) => left - right);
  const deltas = activationBars.slice(1).map((bar, index) => bar - activationBars[index]!);
  const averageBarsBetweenTransitions = deltas.length
    ? deltas.reduce((total, value) => total + value, 0) / deltas.length
    : null;
  const activationRate = evidence.engine.bars > 0 ? activated.length / evidence.engine.bars : null;
  return {
    activated: activated.length,
    blocked: blocked.length,
    failed: failed.length,
    averageBarsBetweenTransitions,
    activationRate,
  };
}

function regimeTimelineSegments(evidence: GridLabRunEvidence): Array<{ state: TrendPoint["state"]; bars: number }> {
  const snapshots = buildTrendPoints(evidence);
  if (snapshots.length === 0) return [];
  const segments: Array<{ state: TrendPoint["state"]; bars: number }> = [];
  for (const snapshot of snapshots) {
    const current = segments[segments.length - 1];
    if (current && current.state === snapshot.state) {
      current.bars += 1;
    } else {
      segments.push({ state: snapshot.state, bars: 1 });
    }
  }
  return segments;
}

function markerStyle(percent: number, color: string): CSSProperties {
  return {
    left: `${percent}%`,
    borderColor: color,
    background: color,
  };
}

function summarizeWarnings(warnings: string[]): Array<{ label: string; description: string; count: number; affectedOrders?: number }> {
  const groups = new Map<string, { label: string; description: string; count: number; affectedOrders?: number }>();
  for (const warning of warnings) {
    const group = warning.startsWith("tight_spacing_economic_risk")
      ? { key: "tight-spacing", label: "Grid spacing may not cover round-trip fees", description: "Review spacing and the declared fee assumptions." }
      : warning.startsWith("rejection:insufficient_base")
        ? { key: "insufficient-base", label: "Sell orders rejected for insufficient base asset", description: "The replay did not have enough base asset for these sell attempts.", affectedOrders: Number(warning.match(/=(\d+)$/)?.[1] ?? 0) }
        : warning.startsWith("fees_paid_recorded")
          ? { key: "fees-recorded", label: "Fees were recorded", description: "The backend recorded fee evidence for this replay." }
          : { key: "other", label: "Other backend warnings", description: "See the technical warning details for the original backend messages." };
    const current = groups.get(group.key);
    if (current) {
      current.count += 1;
      current.affectedOrders = (current.affectedOrders ?? 0) + (group.affectedOrders ?? 0);
    }
    else groups.set(group.key, { ...group, count: 1 });
  }
  return [...groups.values()];
}

function Ticket48Evidence({ evidence }: { evidence: GridLabRunEvidence }) {
  const turnover = evidence.turnover;
  const pairedCycles = evidence.paired_cycles;
  const terminalDisposal = evidence.terminal_disposal;
  const pairedQuoteLabel = turnover ? ` (${turnover.quote_asset})` : " (quote quantity)";
  const terminalDisposalSummary = terminalDisposal
    ? terminalDisposal.terminal_disposal_status === "not_triggered"
      ? terminalDisposal.final_base_holdings_status === "retained_base_holdings"
        ? "No terminal disposal was triggered; base holdings were retained."
        : "No terminal disposal was triggered; no base holdings remained."
      : terminalDisposal.terminal_disposal_status === "not_applicable"
        ? "Terminal disposal was not applicable to this run."
        : terminalDisposal.terminal_disposal_status === "disposed"
          ? "Terminal disposal completed."
          : terminalDisposal.terminal_disposal_status === "partially_disposed"
            ? "Terminal disposal completed only partially."
            : "Terminal disposal evidence is unavailable."
    : null;

  return (
    <section aria-labelledby="run-accounting-evidence-heading">
      <h3 id="run-accounting-evidence-heading">Run accounting evidence</h3>
      <p className="section-copy">
        Backend-computed turnover, completed paired rung cycles, and terminal holdings for this single run.
      </p>

      <section aria-labelledby="turnover-evidence-heading">
        <h4 id="turnover-evidence-heading">Turnover</h4>
        {!turnover ? (
          <p className="note">Turnover: Not available in this evidence version.</p>
        ) : (
          <dl className="production-provenance">
            <div><dt>Definition</dt><dd>Executed quote notional divided by initial quote allocation; fees excluded.</dd></div>
            <div><dt>Quote asset</dt><dd>{turnover.quote_asset}</dd></div>
            <div><dt>Initial quote allocation</dt><dd>{turnover.initial_quote_allocation} {turnover.quote_asset}</dd></div>
            <div><dt>Executed quote notional</dt><dd>{turnover.executed_quote_notional} {turnover.quote_asset}</dd></div>
            <div><dt>Bootstrap executed quote notional</dt><dd>{turnover.bootstrap_executed_quote_notional} {turnover.quote_asset}</dd></div>
            <div><dt>Strategy or other executed quote notional</dt><dd>{turnover.strategy_or_other_executed_quote_notional} {turnover.quote_asset}</dd></div>
            <div><dt>Flatten or margin-liquidation executed quote notional</dt><dd>{turnover.flatten_or_margin_liquidation_executed_quote_notional} {turnover.quote_asset}</dd></div>
            <div><dt>Turnover ratio</dt><dd>{turnover.turnover_ratio === null || turnover.turnover_ratio === undefined ? "Unavailable" : turnover.turnover_ratio}</dd></div>
          </dl>
        )}
      </section>

      <section aria-labelledby="paired-cycle-evidence-heading">
        <h4 id="paired-cycle-evidence-heading">Completed paired rung cycles</h4>
        {!pairedCycles ? (
          <p className="note">Paired rung cycles: Not available in this evidence version.</p>
        ) : pairedCycles.status === "unavailable" ? (
          <p className="note">
            Paired rung cycle evidence is unavailable for this run. Backend reason: {pairedCycles.unavailable_reason ?? "not provided"}.
          </p>
        ) : pairedCycles.completed_cycle_count === 0 ? (
          <p>0 completed paired rung cycles. The backend computed this section and found no completed cycles.</p>
        ) : (
          <>
            <p>{pairedCycles.completed_cycle_count} completed paired rung cycles.</p>
            <div className="chart-table-wrap">
              <table className="chart-table">
                <caption>Backend-computed completed paired rung cycle details</caption>
                <thead>
                  <tr>
                    <th scope="col">Cycle</th>
                    <th scope="col">Acquisition quote quantity{pairedQuoteLabel}</th>
                    <th scope="col">Proceeds quote quantity{pairedQuoteLabel}</th>
                    <th scope="col">Realized quote result{pairedQuoteLabel}</th>
                    <th scope="col">Fixed quote principal{pairedQuoteLabel}</th>
                    <th scope="col">Attributable fees</th>
                  </tr>
                </thead>
                <tbody>
                  {(pairedCycles.completed_cycles ?? []).map((cycle) => (
                    <tr key={cycle.cycle_id}>
                      <th scope="row">{cycle.cycle_id}</th>
                      <td>{cycle.acquisition_quote_quantity}</td>
                      <td>{cycle.proceeds_quote_quantity}</td>
                      <td>{cycle.realized_quote_result}</td>
                      <td>{cycle.fixed_quote_principal}</td>
                      <td>{(cycle.attributable_fees ?? []).length === 0 ? "None" : (cycle.attributable_fees ?? []).map((fee) => `${fee.quantity} ${fee.asset}`).join(", ")}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          </>
        )}
      </section>

      <section aria-labelledby="terminal-disposal-evidence-heading">
        <h4 id="terminal-disposal-evidence-heading">Terminal disposal</h4>
        {!terminalDisposal ? (
          <p className="note">Terminal disposal: Not available in this evidence version.</p>
        ) : (
          <>
            <p>{terminalDisposalSummary}</p>
            <dl className="production-provenance">
              <div><dt>Final base holdings status</dt><dd>{terminalDisposal.final_base_holdings_status === "retained_base_holdings" ? "Retained base holdings" : "No remaining base holdings"}</dd></div>
              <div><dt>Final base holdings</dt><dd>{terminalDisposal.final_base_holdings}</dd></div>
            </dl>
          </>
        )}
      </section>
    </section>
  );
}

export function GridLabAnalysis({ evidence }: { evidence?: GridLabRunEvidence }) {
  const [selectedTransitionIndex, setSelectedTransitionIndex] = useState(0);
  const [blockedPage, setBlockedPage] = useState(0);

  const snapshots = buildTrendPoints(evidence);
  const transitionRecords = useMemo(
    () => evidence?.posture_evidence
      ? evidence.transition_evidence ?? []
      : (evidence?.epochs ?? []).filter(hasTransitionStatus),
    [evidence],
  );
  const blockedPostures = evidence?.posture_evidence?.blocked_postures ?? [];
  const selectedTransition = transitionRecords[selectedTransitionIndex] ?? transitionRecords[0];
  const summary = evidence ? summarizeEpochs(evidence, transitionRecords, blockedPostures) : null;
  const incompleteMessage = evidence ? incompleteEvidenceMessage(evidence) : null;
  const timelineSegments = evidence ? regimeTimelineSegments(evidence) : [];
  const quoteAsset = evidence?.dataset.selection.dataset?.quote_asset ?? "USDT";
  const effectiveGrid = (evidence?.submitted_configuration.effective ?? {}) as {
    grid?: { adaptation_mode?: string };
  };
  const metrics = (evidence?.engine.metrics ?? {}) as Record<string, unknown>;
  const unverifiedSections = evidence?.provenance.unverified_sections ?? [];
  const warnings = evidence?.warnings ?? [];
  const warningSummary = summarizeWarnings(warnings);
  const exposureBlockedPeriods = evidence?.posture_evidence
    ? []
    : (evidence?.epochs ?? []).filter(
      (epoch) => epoch.status === "blocked" || epoch.decision_outcome === "BLOCK_EXPOSURE",
    );
  const exposurePreview = exposureBlockedPeriods.slice(0, 12);
  const blockedPageSize = 50;
  const blockedPageCount = Math.max(1, Math.ceil(exposureBlockedPeriods.length / blockedPageSize));
  const currentBlockedPage = Math.min(blockedPage, blockedPageCount - 1);
  const blockedPageStart = currentBlockedPage * blockedPageSize;
  const blockedPagePeriods = exposureBlockedPeriods.slice(blockedPageStart, blockedPageStart + blockedPageSize);
  const stateLegend = snapshots.length > 0
    ? Array.from(new Set(snapshots.map((snapshot) => snapshot.state)))
    : [];

  useEffect(() => {
    setBlockedPage(0);
  }, [evidence?.submitted_configuration.effective_identity]);

  const trendOverlay = snapshots.length > 0
    ? {
        price: snapshots.map((snapshot) => snapshot.close),
        ema: snapshots.map((snapshot) => snapshot.fastEma),
        slowEma: snapshots.map((snapshot) => snapshot.slowEma),
      }
    : {
        price: evidence?.engine.price_curve ?? [],
        ema: [],
        slowEma: [],
      };

  if (!evidence) {
    return (
      <section className="production-data">
        <h2>Evidence</h2>
        <p className="note">Run a backend job to see the regime analysis views.</p>
      </section>
    );
  }

  return (
    <section className="production-data">
      <div className="result-heading">
        <div>
          <h2>Evidence</h2>
          <p className="section-copy">Backend-owned replay evidence with regime timeline, indicator overlays, and transition details.</p>
        </div>
        <span className="scope">
          {effectiveGrid.grid?.adaptation_mode === "regime_aware"
            ? "REGIME AWARE"
            : effectiveGrid.grid?.adaptation_mode === "legacy_price_drift"
              ? "LEGACY RECENTER"
              : "FIXED"}
        </span>
      </div>

      {incompleteMessage && (
        <div className="validation-warning" role="alert">
          <strong>Evidence incomplete</strong>
          <p>{incompleteMessage}</p>
          {unverifiedSections.length > 0 && (
            <p className="note">Unverified sections: {unverifiedSections.join(", ")}</p>
          )}
          <p className="note">
            "Computed" means every required evidence section was derived from a real backend execution over the
            declared inputs; it does not mean every regime cell had to occur. A market genuinely never entering a
            cell is itself an honest computed result, not missing evidence.
          </p>
        </div>
      )}

      <div className="summary-grid">
        <article><span>Final equity</span><strong>{formatMoney(evidence.engine.final_equity, quoteAsset)}</strong></article>
        <article><span>Fees paid</span><strong>{formatMoney(evidence.engine.fees_paid, quoteAsset)}</strong></article>
        <article><span>Trades</span><strong>{formatNumber(typeof metrics.n_trades === "number" ? metrics.n_trades : null, 0)}</strong></article>
        <article><span>State</span><strong>{formatMaybeText(transitionRecords.length ? transitionRecords[0]?.confirmed_state : evidence.epochs[evidence.epochs.length - 1]?.confirmed_state)}</strong></article>
      </div>

      {summary && (
        <div className="summary-grid">
          <article><span>Activated transitions</span><strong>{summary.activated}</strong></article>
          <article><span>Blocked transitions</span><strong>{summary.blocked}</strong></article>
          <article><span>Failed transitions</span><strong>{summary.failed}</strong></article>
          <article><span>Average bars between activations</span><strong>{summary.averageBarsBetweenTransitions === null ? "—" : formatNumber(summary.averageBarsBetweenTransitions, 2)}</strong></article>
        </div>
      )}

      {warnings.length > 0 && (
        <section style={{ marginTop: 16 }}>
          <h3>Warnings</h3>
          <ul>
            {warningSummary.map((warning) => (
              <li key={warning.label}>
                <strong>{warning.label}</strong> — {warning.affectedOrders
                  ? `${warning.affectedOrders} rejected ${warning.affectedOrders === 1 ? "order" : "orders"}.`
                  : `${warning.count} ${warning.count === 1 ? "occurrence" : "occurrences"}.`} {warning.description}
              </li>
            ))}
          </ul>
          <details className="disclosure-section">
            <summary>Technical warning details ({warnings.length})</summary>
            <ul>
              {warnings.map((warning, index) => <li key={`${warning}-${index}`}><code>{warning}</code></li>)}
            </ul>
          </details>
        </section>
      )}

      <Ticket48Evidence evidence={evidence} />

      <section>
        <h3>Price with EMA overlay</h3>
        <article className="professional-chart">
          <div className="chart-title">
            <strong>Price with EMA overlay</strong>
            <span>{snapshots.length > 0 ? `${snapshots.length} backend bars` : `${evidence.engine.price_curve.length} price points`}</span>
          </div>
          <svg aria-label="Price with EMA overlay" className="analysis-chart" role="img" viewBox="0 0 1000 220" preserveAspectRatio="none">
            {(() => {
              const series = trendOverlay.price.filter((value): value is number => Number.isFinite(value));
              const emaSeries = trendOverlay.ema.filter((value): value is number => Number.isFinite(value));
              const slowSeries = trendOverlay.slowEma.filter((value): value is number => Number.isFinite(value));
              const domain = [...series, ...emaSeries, ...slowSeries];
              const min = domain.length ? Math.min(...domain) : 0;
              const max = domain.length ? Math.max(...domain) : 1;
              const span = max - min || 1;
              const points = (values: Array<number | null | undefined>) => values
                .map((value, index) => ({ value, index }))
                .filter((point): point is { value: number; index: number } => Number.isFinite(point.value))
                .map((point) => {
                  const x = series.length > 1 ? (point.index / (series.length - 1)) * 1000 : 500;
                  const y = 220 - ((point.value - min) / span) * 220;
                  return `${x.toFixed(1)},${y.toFixed(1)}`;
                })
                .join(" ");
              return (
                <>
                  <polyline points={points(trendOverlay.price)} fill="none" stroke="#f0b90b" strokeWidth="4" />
                  <polyline points={points(trendOverlay.ema)} fill="none" stroke="#5ee6b2" strokeWidth="3" strokeDasharray="10 8" />
                  <polyline points={points(trendOverlay.slowEma)} fill="none" stroke="#8bc4ff" strokeWidth="2" strokeDasharray="4 6" />
                </>
              );
            })()}
          </svg>
          <div className="chart-caption">
            <span>Price</span>
            <span>EMA / slow EMA from backend snapshots</span>
          </div>
        </article>
      </section>

      <section>
        <h3>RSI, ADX, ATR, and volatility evidence</h3>
        <div className="chart-analysis-grid">
          {metricChart({ title: "RSI", series: snapshots.map((snapshot) => snapshot.rsi), accent: "#f0b90b", subtitle: "0 → 100" })}
          {metricChart({ title: "ADX", series: snapshots.map((snapshot) => snapshot.adx), accent: "#8bc4ff" })}
          {metricChart({ title: "ATR", series: snapshots.map((snapshot) => snapshot.atr), accent: "#5ee6b2" })}
          {metricChart({ title: "Volatility percentile", series: snapshots.map((snapshot) => snapshot.volatilityPercentile), accent: "#ff8190", subtitle: "0 → 1" })}
        </div>
      </section>

      <section>
        <h3>Regime timeline</h3>
        <div className="production-provenance">
          <div><strong>Confirmed states</strong><span>{stateLegend.length > 0 ? stateLegend.join(" · ") : "No regime snapshots returned"}</span></div>
          <div><strong>Timeline source</strong><span>{snapshots.length.toLocaleString("en-US")} backend snapshots, {evidence.epochs.length.toLocaleString("en-US")} grid plan epochs, and {transitionRecords.length.toLocaleString("en-US")} transition records</span></div>
        </div>
        <div style={{ position: "relative", marginTop: 12 }}>
          <div
            role="img"
            aria-label="Regime timeline track"
            style={{
              display: "flex",
              height: 22,
              borderRadius: 999,
              overflow: "hidden",
              border: "1px solid rgba(157, 174, 195, 0.24)",
              background: "rgba(8, 15, 23, 0.78)",
            }}
          >
            {timelineSegments.length > 0 ? timelineSegments.map((segment) => (
              <div
                key={`${segment.state}-${segment.bars}`}
                style={{
                  flexGrow: segment.bars,
                  flexBasis: 0,
                  background: STATE_COLORS[segment.state],
                }}
                title={`${segment.state} · ${segment.bars} bars`}
                aria-label={`${segment.state} for ${segment.bars} bars`}
              />
            )) : (
              <div style={{ flex: 1, display: "grid", placeItems: "center", color: "#9daec3", fontSize: 12 }}>
                No timeline data
              </div>
            )}
          </div>
          <div style={{ position: "absolute", inset: 0, pointerEvents: "none" }}>
            {transitionRecords.map((epoch, index) => {
              const barIndex = epoch.activation_bar_index ?? epoch.bar_index ?? 0;
              const percent = evidence.engine.bars > 1 ? (barIndex / (evidence.engine.bars - 1)) * 100 : 50;
              const color = epoch.status === "failed" ? "#ff8190" : epoch.status === "blocked" ? "#f0b90b" : "#5ee6b2";
              return (
                <button
                  key={`${epoch.epoch_index}-${barIndex}-${epoch.status}`}
                  type="button"
                  aria-label={`Transition marker ${transitionLabel(epoch)}`}
                  title={`${transitionLabel(epoch)} · ${epoch.confirmed_state ?? "—"} · ${epoch.reason ?? ""}`}
                  onClick={() => setSelectedTransitionIndex(index)}
                  style={{
                    ...markerStyle(percent, color),
                    position: "absolute",
                    top: -10,
                    width: 16,
                    height: 16,
                    borderRadius: 999,
                    borderWidth: 3,
                    borderStyle: "solid",
                    transform: "translateX(-50%)",
                    cursor: "pointer",
                    boxShadow: "0 0 0 3px rgba(8, 15, 23, 0.72)",
                    pointerEvents: "auto",
                  }}
                />
              );
            })}
          </div>
        </div>

        <details className="disclosure-section" style={{ marginTop: 12 }}>
          <summary>
            Accessible timeline table
            <small className="field-help">Bar-range table alternative to the visual regime timeline above</small>
          </summary>
          {unverifiedSections.includes("regime_timeline") || unverifiedSections.includes("epochs") ? (
            <p className="field-help">Transition evidence unavailable: the backend has not yet computed this section.</p>
          ) : transitionRecords.length === 0 ? (
            <p className="field-help">No transition occurred during this replay; the classifier stayed in one confirmed state throughout.</p>
          ) : (
            <div className="chart-table-wrap">
              <table className="chart-table">
                <caption className="visually-hidden">Every recorded regime transition attempt, in bar order</caption>
                <thead>
                  <tr>
                    <th scope="col">Bar</th>
                    <th scope="col">Status</th>
                    <th scope="col">Confirmed state</th>
                    <th scope="col">Reason</th>
                  </tr>
                </thead>
                <tbody>
                  {transitionRecords.map((epoch, index) => (
                    <tr key={`${epoch.epoch_index}-${epoch.bar_index}-${index}`}>
                      <th scope="row">{epoch.activation_bar_index ?? epoch.bar_index ?? "—"}</th>
                      <td>{epoch.status ?? "—"}</td>
                      <td>{epoch.confirmed_state ?? "—"}</td>
                      <td>{epoch.reason ?? "—"}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          )}
        </details>

        {selectedTransition && (
          <section className="production-data" style={{ marginTop: 16 }}>
            <div className="result-heading">
              <div>
                <h4>Transition details</h4>
                <p className="section-copy">{transitionLabel(selectedTransition)}</p>
              </div>
              <span className="scope">{selectedTransition.decision_outcome ?? "NO OUTCOME"}</span>
            </div>
            <div className="production-provenance">
              <div><strong>Reason</strong><span>{selectedTransition.reason ?? "—"}</span></div>
              <div><strong>Decision outcome</strong><span>{selectedTransition.decision_outcome ?? "—"}</span></div>
              <div><strong>Validation</strong><span>{selectedTransition.validation_passed === null || selectedTransition.validation_passed === undefined ? "—" : selectedTransition.validation_passed ? "passed" : "failed"}</span></div>
              <div><strong>Validation reason</strong><span>{selectedTransition.validation_reason ?? "—"}</span></div>
            </div>

            <div className="summary-grid">
              <article><span>Confirmed state</span><strong>{selectedTransition.confirmed_state ?? "—"}</strong></article>
              <article><span>Requested action</span><strong>{selectedTransition.requested_action ?? "—"}</strong></article>
              <article><span>Activation bar</span><strong>{selectedTransition.activation_bar_index ?? selectedTransition.bar_index ?? "—"}</strong></article>
              <article><span>Activated epoch</span><strong>{selectedTransition.activated_epoch_index ?? "—"}</strong></article>
            </div>

            <h5>Gate outcomes</h5>
            <div className="chart-table-wrap">
              <table className="chart-table">
                <thead>
                  <tr>
                    <th>Name</th>
                    <th>Passed</th>
                    <th>Observed</th>
                    <th>Threshold</th>
                    <th>Reason</th>
                  </tr>
                </thead>
                <tbody>
                  {(selectedTransition.gates ?? []).map((gate) => (
                    <tr key={`${gate.name}-${gate.reason}`}>
                      <th>{gate.name}</th>
                      <td>{gate.passed ? "passed" : "failed"}</td>
                      <td><code>{JSON.stringify(gate.observed)}</code></td>
                      <td><code>{JSON.stringify(gate.threshold)}</code></td>
                      <td>{gate.reason}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>

            <div className="summary-grid" style={{ marginTop: 16 }}>
              <article><span>Base holdings</span><strong>{formatNumber(selectedTransition.reconciled_base_inventory, 8)}</strong></article>
              <article><span>Quote holdings</span><strong>{formatNumber(selectedTransition.reconciled_quote_holdings, 8)}</strong></article>
              <article><span>Late fill order ids</span><strong>{(selectedTransition.late_fill_order_ids ?? []).length > 0 ? (selectedTransition.late_fill_order_ids ?? []).join(", ") : "—"}</strong></article>
              <article><span>Late fill client tags</span><strong>{(selectedTransition.late_fill_client_tags ?? []).length > 0 ? (selectedTransition.late_fill_client_tags ?? []).join(", ") : "—"}</strong></article>
            </div>
          </section>
        )}
      </section>

      {evidence.posture_evidence && (
        <section>
          <h3>Transition posture evidence</h3>
          <p className="section-copy">
            Compact schema {evidence.posture_evidence.schema_version}; {evidence.posture_evidence.source_record_count} raw records represented by {evidence.posture_evidence.compacted_record_count} retained posture records and material changes.
          </p>
          <div className="summary-grid">
            <article><span>Grid plan epochs</span><strong>{evidence.epochs.length}</strong></article>
            <article><span>Blocked posture intervals</span><strong>{blockedPostures.length}</strong></article>
            <article><span>Failed transitions</span><strong>{transitionRecords.filter((record) => record.status === "failed").length}</strong></article>
            <article><span>Successful transitions</span><strong>{transitionRecords.filter((record) => record.status === "activated").length}</strong></article>
          </div>
          <details className="disclosure-section">
            <summary>Grid plan epochs ({evidence.epochs.length})</summary>
            <div className="chart-table-wrap">
              <table className="chart-table">
                <caption className="visually-hidden">Grid plan epoch events</caption>
                <thead><tr><th>Epoch</th><th>Bar</th><th>Status</th><th>Reason</th></tr></thead>
                <tbody>{evidence.epochs.map((epoch) => (
                  <tr key={`plan-${epoch.epoch_index}`}>
                    <th>{epoch.epoch_index}</th>
                    <td>{epoch.bar_index ?? "—"}</td>
                    <td>{epoch.status ?? "created"}</td>
                    <td>{epoch.reason ?? "—"}</td>
                  </tr>
                ))}</tbody>
              </table>
            </div>
          </details>
          <h4>Blocked posture intervals</h4>
          {blockedPostures.length === 0 ? <p className="note">No blocked posture intervals were recorded.</p> : <BlockedPostureIntervalsTable intervals={blockedPostures} />}
          <h4>Failed transitions</h4>
          {transitionRecords.filter((record) => record.status === "failed").length === 0 ? <p className="note">No failed transitions were recorded.</p> : <TransitionOutcomeTable records={transitionRecords.filter((record) => record.status === "failed")} caption="Failed transitions" />}
          <h4>Successful transitions</h4>
          {transitionRecords.filter((record) => record.status === "activated").length === 0 ? <p className="note">No successful transitions were recorded.</p> : <TransitionOutcomeTable records={transitionRecords.filter((record) => record.status === "activated")} caption="Successful transitions" />}
        </section>
      )}

      <section>
        <h3>Exposure-blocked periods</h3>
        {exposureBlockedPeriods.length === 0 ? (
          <p className="note">No exposure-blocked periods were recorded.</p>
        ) : (
          <>
            <p className="section-copy">
              {exposureBlockedPeriods.length} exposure-blocked {exposureBlockedPeriods.length === 1 ? "period" : "periods"} recorded.
              {exposureBlockedPeriods.length > 1 && ` Bars ${exposureBlockedPeriods[0]?.bar_index ?? "—"} to ${exposureBlockedPeriods[exposureBlockedPeriods.length - 1]?.bar_index ?? "—"}.`}
              {exposureBlockedPeriods.length > exposurePreview.length && ` Showing the first ${exposurePreview.length} below.`}
            </p>
            <BlockedPeriodsTable periods={exposurePreview} caption="Exposure-blocked period preview" />
            {exposureBlockedPeriods.length > exposurePreview.length && (
              <details className="disclosure-section">
                <summary>View all {exposureBlockedPeriods.length} exposure-blocked periods</summary>
                <p className="section-copy" role="status">
                  Showing {blockedPageStart + 1}–{Math.min(blockedPageStart + blockedPageSize, exposureBlockedPeriods.length)} of {exposureBlockedPeriods.length}. Page {currentBlockedPage + 1} of {blockedPageCount}.
                </p>
                <BlockedPeriodsTable periods={blockedPagePeriods} caption="Paginated exposure-blocked periods" />
                <p>
                  <button type="button" disabled={currentBlockedPage === 0} onClick={() => setBlockedPage((page) => Math.max(0, page - 1))}>Previous blocked periods</button>{" "}
                  <button type="button" disabled={currentBlockedPage >= blockedPageCount - 1} onClick={() => setBlockedPage((page) => Math.min(blockedPageCount - 1, page + 1))}>Next blocked periods</button>
                </p>
              </details>
            )}
          </>
        )}
      </section>
    </section>
  );
}

function BlockedPeriodsTable({ periods, caption }: { periods: GridLabEpochEvidence[]; caption: string }) {
  return (
    <div className="chart-table-wrap">
      <table className="chart-table">
        <caption className="visually-hidden">{caption}</caption>
            <thead>
              <tr>
                <th>Epoch</th>
                <th>Bar</th>
                <th>State</th>
                <th>Outcome</th>
                <th>Reason</th>
              </tr>
            </thead>
            <tbody>
              {periods.map((epoch) => (
                <tr key={`blocked-${epoch.epoch_index}`}>
                  <th>{epoch.epoch_index}</th>
                  <td>{epoch.bar_index ?? "—"}</td>
                  <td>{epoch.confirmed_state ?? "—"}</td>
                  <td>{epoch.decision_outcome ?? epoch.status ?? "—"}</td>
                  <td>{epoch.validation_reason ?? epoch.reason ?? "Blocked exposure"}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
  );
}

function BlockedPostureIntervalsTable({ intervals }: { intervals: GridLabBlockedPostureInterval[] }) {
  return (
    <div className="chart-table-wrap">
      <table className="chart-table">
        <caption className="visually-hidden">Blocked posture intervals</caption>
        <thead><tr><th>Bars</th><th>Duration</th><th>Occurrences</th><th>Effective reason</th><th>Exit</th></tr></thead>
        <tbody>{intervals.map((interval) => (
          <tr key={`posture-${interval.first_record_index}`}>
            <th>{interval.first_bar_index ?? "—"}–{interval.last_bar_index ?? "—"}</th>
            <td>{interval.duration_bars}</td>
            <td>{interval.occurrence_count}</td>
            <td>{interval.effective_reason}</td>
            <td>{interval.exit.kind}{interval.exit.bar_index === null || interval.exit.bar_index === undefined ? "" : ` · bar ${interval.exit.bar_index}`}</td>
          </tr>
        ))}</tbody>
      </table>
    </div>
  );
}

function TransitionOutcomeTable({ records, caption }: { records: GridLabEpochEvidence[]; caption: string }) {
  return (
    <div className="chart-table-wrap">
      <table className="chart-table">
        <caption className="visually-hidden">{caption}</caption>
        <thead><tr><th>Bar</th><th>State</th><th>Action</th><th>Reason</th></tr></thead>
        <tbody>{records.map((record) => (
          <tr key={`outcome-${record.epoch_index}`}>
            <th>{record.activation_bar_index ?? record.bar_index ?? "—"}</th>
            <td>{record.confirmed_state ?? "—"}</td>
            <td>{record.requested_action ?? "—"}</td>
            <td>{record.failure_reason ?? record.reason ?? "—"}</td>
          </tr>
        ))}</tbody>
      </table>
    </div>
  );
}
