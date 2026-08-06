import type { GridLabRunEvidence, GridLabRunJob } from "../research/port";

type ComparisonMode = "regime_aware" | "fixed" | "legacy_price_drift";

export type GridLabComparisonRun = {
  label: string;
  mode: ComparisonMode;
  evidence?: GridLabRunEvidence;
  job?: GridLabRunJob;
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

export function GridLabComparison({
  runs,
  quoteAsset = "USDT",
  onRunBaselines,
  running = false,
  disabled = false,
}: {
  runs: GridLabComparisonRun[];
  quoteAsset?: string;
  onRunBaselines?: () => void;
  running?: boolean;
  disabled?: boolean;
}) {
  const regimeAware = runs.find((run) => run.mode === "regime_aware");
  const baselines = runs.filter((run) => run.mode !== "regime_aware");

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
    <section className="production-data">
      <div className="result-heading">
        <div>
          <h2>Baseline comparison</h2>
          <p className="section-copy">Compare the backend’s regime-aware run with fixed and legacy price-drift baselines.</p>
        </div>
        <button type="button" onClick={onRunBaselines} disabled={!onRunBaselines || running || disabled}>
          {running ? "Running baselines…" : "Run fixed and legacy baselines"}
        </button>
      </div>

      <div className="summary-grid">
        {runs.map((run) => (
          <article key={`${run.mode}-${run.label}`}>
            <span>{run.label}</span>
            <strong>{modeBadge(run.mode)}</strong>
            <small className="field-help">{modeLabel(run.mode)}</small>
            <small className="field-help">{run.job?.status ?? (run.evidence ? "COMPLETED" : "pending")}</small>
          </article>
        ))}
      </div>

      <div className="chart-table-wrap">
        <table className="chart-table">
          <thead>
            <tr>
              <th>Metric</th>
              {runs.map((run) => <th key={`${run.mode}-metric-header`}>{run.label}</th>)}
            </tr>
          </thead>
          <tbody>
            {metrics.map((metric) => (
              <tr key={metric.key}>
                <th>{metric.label}</th>
                {runs.map((run) => (
                  <td key={`${run.mode}-${metric.key}`}>{metricValue(run.evidence, metric.key, quoteAsset)}</td>
                ))}
              </tr>
            ))}
            <tr>
              <th>Evidence status</th>
              {runs.map((run) => (
                <td key={`${run.mode}-status`}>{evidenceStatus(run.evidence)}</td>
              ))}
            </tr>
          </tbody>
        </table>
      </div>

      {regimeAware?.evidence && baselines.length > 0 && (
        <div className="chart-table-wrap" style={{ marginTop: 16 }}>
          <table className="chart-table">
            <thead>
              <tr>
                <th>Raw delta vs regime-aware</th>
                <th>{baselines[0]?.label ?? "Baseline"}</th>
                <th>{baselines[1]?.label ?? "Baseline"}</th>
              </tr>
            </thead>
            <tbody>
              <tr>
                <th>Final equity</th>
                <td>{deltaValue(baselines[0]?.evidence?.engine.final_equity, currentFinalEquity ?? undefined, (value) => formatMoney(value, quoteAsset))}</td>
                <td>{deltaValue(baselines[1]?.evidence?.engine.final_equity, currentFinalEquity ?? undefined, (value) => formatMoney(value, quoteAsset))}</td>
              </tr>
              <tr>
                <th>Fees paid</th>
                <td>{deltaValue(baselines[0]?.evidence?.engine.fees_paid, currentFees ?? undefined, (value) => formatMoney(value, quoteAsset))}</td>
                <td>{deltaValue(baselines[1]?.evidence?.engine.fees_paid, currentFees ?? undefined, (value) => formatMoney(value, quoteAsset))}</td>
              </tr>
              <tr>
                <th>Total return</th>
                <td>{deltaValue((baselines[0]?.evidence?.engine.metrics as Record<string, unknown> | undefined)?.total_return as number | undefined, currentReturn ?? undefined, formatPercent)}</td>
                <td>{deltaValue((baselines[1]?.evidence?.engine.metrics as Record<string, unknown> | undefined)?.total_return as number | undefined, currentReturn ?? undefined, formatPercent)}</td>
              </tr>
            </tbody>
          </table>
          <p className="note">Delta cells are raw arithmetic differences between backend-run results; they are not new metrics.</p>
        </div>
      )}
    </section>
  );
}
