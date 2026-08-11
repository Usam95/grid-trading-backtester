import type { GridLabRunEvidence, GridLabRunJob } from "../research/port";
import { IdentityValue } from "../components/IdentityValue";

type ComparisonMode = "regime_aware" | "fixed" | "legacy_price_drift";

export type GridLabComparisonRun = {
  label: string;
  mode: ComparisonMode;
  evidence?: GridLabRunEvidence;
  job?: GridLabRunJob;
  /** True for the run currently configured in the form above, as opposed to
   * an on-demand baseline run submitted purely for comparison. */
  isCurrent?: boolean;
};

function formatMoney(value: number | null | undefined, quoteAsset: string): string {
  if (value === null || value === undefined || Number.isNaN(value)) return "—";
  return `${new Intl.NumberFormat("en-US", {
    minimumFractionDigits: 2,
    maximumFractionDigits: 2,
  }).format(value)} ${quoteAsset}`;
}

function formatPercent(value: number | null | undefined): string {
  if (value === null || value === undefined || Number.isNaN(value)) return "—";
  return `${value >= 0 ? "+" : ""}${(value * 100).toFixed(2)}%`;
}

function formatNumber(value: number | null | undefined): string {
  if (value === null || value === undefined || Number.isNaN(value)) return "—";
  return new Intl.NumberFormat("en-US", { maximumFractionDigits: 4 }).format(value);
}

function modeLabel(mode: ComparisonMode): string {
  if (mode === "regime_aware") return "Regime-aware transitions";
  if (mode === "legacy_price_drift") return "Legacy price-drift recentering";
  return "Fixed ladder";
}

function modeBadge(mode: ComparisonMode): string {
  if (mode === "regime_aware") return "REGIME AWARE";
  if (mode === "legacy_price_drift") return "LEGACY RECENTER";
  return "FIXED";
}

function metricValue(
  evidence: GridLabRunEvidence | undefined,
  metric: "final_equity" | "fees_paid" | "total_return" | "max_drawdown" | "n_trades" | "win_rate" | "bars",
  quoteAsset: string,
): string {
  if (!evidence) return "—";
  const metrics = evidence.engine.metrics as Record<string, unknown>;
  switch (metric) {
    case "final_equity":
      return formatMoney(evidence.engine.final_equity, quoteAsset);
    case "fees_paid":
      return formatMoney(evidence.engine.fees_paid, quoteAsset);
    case "total_return":
      return formatPercent(typeof metrics.total_return === "number" ? metrics.total_return : null);
    case "max_drawdown":
      return formatPercent(typeof metrics.max_drawdown === "number" ? metrics.max_drawdown : null);
    case "n_trades":
      return formatNumber(typeof metrics.n_trades === "number" ? metrics.n_trades : null);
    case "win_rate":
      return formatPercent(typeof metrics.win_rate === "number" ? metrics.win_rate : null);
    case "bars":
      return formatNumber(evidence.engine.bars);
  }
}

function deltaValue(
  left: number | undefined,
  right: number | undefined,
  formatter: (value: number | null | undefined) => string,
): string {
  if (left === undefined || right === undefined || Number.isNaN(left) || Number.isNaN(right)) {
    return "—";
  }
  return formatter(left - right);
}

function evidenceStatus(evidence: GridLabRunEvidence | undefined): string {
  if (!evidence) return "pending";
  if (!evidence.provenance.computed || (evidence.provenance.unverified_sections ?? []).length > 0) {
    return "incomplete";
  }
  return "complete";
}

function effectiveAdaptationMode(evidence: GridLabRunEvidence | undefined): ComparisonMode | undefined {
  const grid = evidence?.submitted_configuration.effective.grid;
  if (!grid || typeof grid !== "object") return undefined;
  const mode = (grid as Record<string, unknown>).adaptation_mode;
  return mode === "fixed" || mode === "legacy_price_drift" || mode === "regime_aware" ? mode : undefined;
}

export function GridLabComparison({
  runs,
  quoteAsset = "USDT",
  onRunBaselines,
  running = false,
  disabled = false,
  regimeAwareRequiredHint,
}: {
  runs: GridLabComparisonRun[];
  quoteAsset?: string;
  onRunBaselines?: () => void;
  running?: boolean;
  disabled?: boolean;
  /** When set, baselines cannot be requested yet (the current run is not
   * Regime aware) and this explains what to run next instead of showing a
   * button that would otherwise silently do nothing useful. */
  regimeAwareRequiredHint?: string;
}) {
  // A genuine regime-aware result — never assumed from the current run's
  // slot, always derived from an entry whose own mode is regime_aware.
  const regimeAware = runs.find((run) => run.mode === "regime_aware" && run.evidence);
  const baselines = runs.filter((run) => run.mode !== "regime_aware");
  const hasAnyEvidence = runs.some((run) => run.evidence);
  const anchorJob = runs.find((run) => run.isCurrent)?.job;
  const anchorRequest = anchorJob?.request;
  const anchorEvidence = anchorJob?.result ?? undefined;
  const effectiveMode = effectiveAdaptationMode(anchorEvidence);
  const requestedMode = anchorRequest?.spec?.grid?.adaptation_mode;
  const configurationIdentityMismatch = requestedMode && effectiveMode && requestedMode !== effectiveMode;

  const metrics = [
    { key: "bars", label: "Bars" },
    { key: "final_equity", label: "Final equity" },
    { key: "fees_paid", label: "Fees paid" },
    { key: "total_return", label: "Total return" },
    { key: "max_drawdown", label: "Max drawdown" },
    { key: "n_trades", label: "Trades" },
    { key: "win_rate", label: "Win rate" },
  ] as const;

  const currentEvidence = regimeAware?.evidence;
  const currentFinalEquity = currentEvidence?.engine.final_equity ?? null;
  const currentFees = currentEvidence?.engine.fees_paid ?? null;
  const currentReturn = currentEvidence
    ? (currentEvidence.engine.metrics as Record<string, unknown>).total_return as number | undefined
    : undefined;

  return (
    <section className="production-data" aria-labelledby="grid-lab-comparison-heading">
      <div className="result-heading">
        <div>
          <h2 id="grid-lab-comparison-heading">Baseline comparison</h2>
          <p className="section-copy">
            Compare Fixed, Legacy price-drift, and Regime aware runs of the same dataset, range, and strict-replay
            setting. Regime-aware deltas only appear once a genuine Regime aware result exists.
          </p>
          {configurationIdentityMismatch && (
            <p className="error" role="alert">
              Configuration identity mismatch: the submitted job requested {requestedMode}, but effective evidence reports {effectiveMode}.
            </p>
          )}
        </div>
        {regimeAwareRequiredHint ? (
          <p className="field-help" role="status">{regimeAwareRequiredHint}</p>
        ) : (
          <button type="button" onClick={onRunBaselines} disabled={!onRunBaselines || running || disabled}>
            {running ? "Running baselines…" : "Run fixed and legacy baselines"}
          </button>
        )}
      </div>

      {!hasAnyEvidence ? (
        <p className="field-help">
          Run a backtest above to see evidence here. Once a Regime aware run has completed, Fixed and Legacy
          price-drift baselines can be requested for comparison.
        </p>
      ) : (
        <>
          <div className="summary-grid">
            {anchorRequest && (
              <>
                <article>
                  <span>Comparison dataset identity</span>
                  <IdentityValue value={anchorRequest.dataset_identity} />
                </article>
                <article>
                  <span>Comparison range identity</span>
                  <IdentityValue value={anchorRequest.range_identity} />
                </article>
                <article>
                  <span>Strict replay</span>
                  <strong>{anchorRequest.strict_replay ? "Enabled" : "Disabled"}</strong>
                </article>
              </>
            )}
            {runs.map((run) => (
              <article key={`${run.mode}-${run.label}`}>
                <span>{run.label}{run.isCurrent ? " (current)" : ""}</span>
                <strong>{modeBadge(run.mode)}</strong>
                <small className="field-help">{modeLabel(run.mode)}</small>
                <small className="field-help">{run.job?.status ?? (run.evidence ? "COMPLETED" : "pending")}</small>
              </article>
            ))}
          </div>

          <div className="chart-table-wrap">
            <table className="chart-table">
              <caption className="visually-hidden">Backend evidence metrics by run</caption>
              <thead>
                <tr>
                  <th scope="col">Metric</th>
                  {runs.map((run) => <th scope="col" key={`${run.mode}-metric-header`}>{run.label}</th>)}
                </tr>
              </thead>
              <tbody>
                {metrics.map((metric) => (
                  <tr key={metric.key}>
                    <th scope="row">{metric.label}</th>
                    {runs.map((run) => (
                      <td key={`${run.mode}-${metric.key}`}>{metricValue(run.evidence, metric.key, quoteAsset)}</td>
                    ))}
                  </tr>
                ))}
                <tr>
                  <th scope="row">Evidence status</th>
                  {runs.map((run) => (
                    <td key={`${run.mode}-status`}>{evidenceStatus(run.evidence)}</td>
                  ))}
                </tr>
              </tbody>
            </table>
          </div>

          {regimeAware?.evidence && baselines.some((run) => run.evidence) ? (
            <div className="chart-table-wrap" style={{ marginTop: 16 }}>
              <table className="chart-table">
                <caption className="visually-hidden">Raw arithmetic deltas versus the regime-aware run</caption>
                <thead>
                  <tr>
                    <th scope="col">Raw delta vs regime-aware</th>
                    {baselines.map((baseline) => <th scope="col" key={`${baseline.mode}-delta-header`}>{baseline.label}</th>)}
                  </tr>
                </thead>
                <tbody>
                  <tr>
                    <th scope="row">Final equity</th>
                    {baselines.map((baseline) => (
                      <td key={`${baseline.mode}-final-equity-delta`}>
                        {deltaValue(baseline.evidence?.engine.final_equity, currentFinalEquity ?? undefined, (value) => formatMoney(value, quoteAsset))}
                      </td>
                    ))}
                  </tr>
                  <tr>
                    <th scope="row">Fees paid</th>
                    {baselines.map((baseline) => (
                      <td key={`${baseline.mode}-fees-delta`}>
                        {deltaValue(baseline.evidence?.engine.fees_paid, currentFees ?? undefined, (value) => formatMoney(value, quoteAsset))}
                      </td>
                    ))}
                  </tr>
                  <tr>
                    <th scope="row">Total return</th>
                    {baselines.map((baseline) => (
                      <td key={`${baseline.mode}-return-delta`}>
                        {deltaValue((baseline.evidence?.engine.metrics as Record<string, unknown> | undefined)?.total_return as number | undefined, currentReturn ?? undefined, formatPercent)}
                      </td>
                    ))}
                  </tr>
                </tbody>
              </table>
              <p className="note">Delta cells are raw arithmetic differences between backend-run results; they are not new metrics.</p>
            </div>
          ) : (
            <p className="field-help">
              {regimeAware?.evidence
                ? "Run fixed and legacy baselines above to see deltas against the regime-aware result."
                : "Regime-aware deltas appear once a Regime aware run has completed; Fixed and Legacy runs are shown honestly above without an invented comparison."}
            </p>
          )}
        </>
      )}
    </section>
  );
}
