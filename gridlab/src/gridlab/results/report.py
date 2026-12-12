"""Self-contained HTML report renderer.

Produces a single `.html` string that opens directly in a browser — no build
step, no external CDN, no JavaScript required. Charts are inline SVG generated
in Python. This is the product surface: the artifact a user (or a future
frontend) would download or display.
"""

from __future__ import annotations

import html
import math
from datetime import datetime, timezone
from typing import Optional


def _fmt(v, pct: bool = False, money: bool = False) -> str:
    if v is None:
        return "&mdash;"
    if isinstance(v, bool):
        return "yes" if v else "no"
    if isinstance(v, (int,)) and not pct and not money:
        return str(v)
    try:
        f = float(v)
    except (TypeError, ValueError):
        return html.escape(str(v))
    if math.isnan(f) or math.isinf(f):
        return "&mdash;"
    if pct:
        return f"{f * 100:.2f}%"
    if money:
        return f"{f:,.2f}"
    return f"{f:,.4f}"


def _polyline(
    values: list[float], width: int, height: int, pad: int, vmin: float, vmax: float
) -> str:
    n = len(values)
    if n < 2 or vmax <= vmin:
        return ""
    pts = []
    span = vmax - vmin
    for i, v in enumerate(values):
        x = pad + (width - 2 * pad) * i / (n - 1)
        y = pad + (height - 2 * pad) * (1.0 - (v - vmin) / span)
        pts.append(f"{x:.1f},{y:.1f}")
    return " ".join(pts)


def _line_chart(
    series: dict[str, list[float]], width: int = 900, height: int = 320, pad: int = 36
) -> str:
    """Render multiple normalized series as an inline SVG line chart."""
    all_vals = [v for s in series.values() for v in s if v == v]
    if not all_vals:
        return "<p>No data to chart.</p>"
    vmin, vmax = min(all_vals), max(all_vals)
    if vmax <= vmin:
        vmax = vmin + 1.0
    colors = ["#2563eb", "#16a34a", "#dc2626", "#9333ea", "#ea580c"]
    polylines = []
    legend = []
    for i, (name, vals) in enumerate(series.items()):
        color = colors[i % len(colors)]
        pts = _polyline(vals, width, height, pad, vmin, vmax)
        if pts:
            polylines.append(
                f'<polyline fill="none" stroke="{color}" stroke-width="1.8" points="{pts}"/>'
            )
        legend.append(
            f'<span style="color:{color};font-weight:600">&#9632; {html.escape(name)}</span>'
        )
    # gridlines + axis labels
    grid = []
    for frac in (0.0, 0.25, 0.5, 0.75, 1.0):
        y = pad + (height - 2 * pad) * frac
        val = vmax - (vmax - vmin) * frac
        grid.append(
            f'<line x1="{pad}" y1="{y:.1f}" x2="{width - pad}" y2="{y:.1f}" '
            f'stroke="#e5e7eb" stroke-width="1"/>'
        )
        grid.append(f'<text x="4" y="{y + 4:.1f}" font-size="10" fill="#6b7280">{val:,.0f}</text>')
    svg = (
        f'<svg viewBox="0 0 {width} {height}" width="100%" '
        f'preserveAspectRatio="xMidYMid meet" '
        f'style="background:#fff;border:1px solid #e5e7eb;border-radius:8px">'
        f"{''.join(grid)}{''.join(polylines)}</svg>"
    )
    return svg + '<div class="legend">' + " &nbsp; ".join(legend) + "</div>"


_METRIC_GROUPS = {
    "Returns": [
        ("total_return", "Total Return", True),
        ("cagr", "CAGR", True),
        ("final_equity", "Final Equity", False),
        ("realized_pnl", "Realized PnL", False),
    ],
    "Risk": [
        ("max_drawdown", "Max Drawdown (replay marks)", True),
        ("max_drawdown_duration", "Max DD Duration (bars)", False),
        ("volatility_annual", "Volatility (ann.)", True),
        ("calmar", "Calmar", False),
        ("liquidated", "Liquidated", False),
    ],
    "Risk-Adjusted": [
        ("sharpe", "Sharpe (ann.)", False),
        ("sortino", "Sortino (ann.)", False),
        ("psr", "Probabilistic Sharpe", True),
        ("deflated_sharpe", "Deflated Sharpe", True),
    ],
    "Trades": [
        ("n_trades", "Closed Trades", False),
        ("win_rate", "Win Rate", True),
        ("profit_factor", "Profit Factor", False),
        ("avg_trade_pnl", "Avg Trade PnL", False),
        ("avg_win", "Avg Win", False),
        ("avg_loss", "Avg Loss", False),
        ("avg_bars_held", "Avg Bars Held", False),
    ],
    "Costs": [
        ("fees_paid", "Fees Paid", False),
        ("fee_drag", "Fee Drag", True),
    ],
}


def _metric_card(title: str, rows: list[tuple[str, str, bool]], metrics: dict) -> str:
    body = []
    for key, label, pct in rows:
        if key not in metrics:
            continue
        val = metrics[key]
        money = key in (
            "final_equity",
            "realized_pnl",
            "fees_paid",
            "avg_trade_pnl",
            "avg_win",
            "avg_loss",
        )
        body.append(
            f'<tr><td>{html.escape(label)}</td><td class="num">'
            f"{_fmt(val, pct=pct, money=money)}</td></tr>"
        )
    return (
        f'<div class="card"><h3>{html.escape(title)}</h3>'
        f'<table class="kv">{"".join(body)}</table></div>'
    )


def _benchmarks_table(metrics: dict, benchmarks: Optional[dict]) -> str:
    if not benchmarks:
        return ""
    rows = [
        f'<tr><td>Strategy (grid)</td><td class="num">{_fmt(metrics.get("total_return"), pct=True)}</td>'
        f'<td class="num">{_fmt(metrics.get("max_drawdown"), pct=True)}</td>'
        f'<td class="num">{_fmt(metrics.get("final_equity"), money=True)}</td></tr>'
    ]
    for b in benchmarks.values():
        rows.append(
            f"<tr><td>{html.escape(b['label'])}</td>"
            f'<td class="num">{_fmt(b["total_return"], pct=True)}</td>'
            f'<td class="num">{_fmt(b["max_drawdown"], pct=True)}</td>'
            f'<td class="num">{_fmt(b["final_equity"], money=True)}</td></tr>'
        )
    return (
        '<h2 id="benchmarks">Benchmark Comparison</h2>'
        '<table class="grid"><thead><tr><th>Approach</th><th>Total Return</th>'
        "<th>Max Drawdown</th><th>Final Equity</th></tr></thead>"
        f"<tbody>{''.join(rows)}</tbody></table>"
    )


def _rejections_table(rejections: dict) -> str:
    if not rejections:
        return ""
    rows = "".join(
        f'<tr><td>{html.escape(k)}</td><td class="num">{v}</td></tr>'
        for k, v in sorted(rejections.items(), key=lambda kv: -kv[1])
    )
    return (
        '<h2 id="rejections">Order Rejections</h2>'
        "<p>Orders the engine declined (risk caps, insufficient funds, etc.). "
        "A healthy grid shows few rejections; many rejections mean the grid "
        "is under-capitalised or hitting inventory limits.</p>"
        '<table class="grid"><thead><tr><th>Reason</th><th>Count</th></tr>'
        f"</thead><tbody>{rows}</tbody></table>"
    )


def render_html_report(
    result,
    metrics: dict,
    *,
    benchmarks: Optional[dict] = None,
    title: str = "gridlab — Grid Backtest Report",
    config_summary: Optional[dict] = None,
) -> str:
    equity = list(result.equity)
    close = list(result.close)
    # Normalise price to the equity's starting scale for visual comparison.
    series: dict[str, list[float]] = {}
    if equity:
        series["Equity"] = equity
    if close and equity:
        scale = equity[0] / close[0] if close[0] else 1.0
        series["Price (scaled)"] = [c * scale for c in close]

    chart = _line_chart(series) if series else "<p>No equity data.</p>"

    cards = "".join(_metric_card(group, rows, metrics) for group, rows in _METRIC_GROUPS.items())

    cfg_rows = ""
    if config_summary:
        cfg_rows = "".join(
            f'<tr><td>{html.escape(str(k))}</td><td class="num">{html.escape(str(v))}</td></tr>'
            for k, v in config_summary.items()
        )
        cfg_rows = (
            '<h2 id="config">Run Configuration</h2>'
            f'<table class="grid"><tbody>{cfg_rows}</tbody></table>'
        )

    generated = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC")
    start = result.timestamps[0].strftime("%Y-%m-%d") if result.timestamps else "?"
    end = result.timestamps[-1].strftime("%Y-%m-%d") if result.timestamps else "?"

    return f"""<!DOCTYPE html>
<html lang="en"><head><meta charset="utf-8"/>
<meta name="viewport" content="width=device-width, initial-scale=1"/>
<title>{html.escape(title)}</title>
<style>
  :root {{ --bg:#f8fafc; --fg:#0f172a; --muted:#64748b; --accent:#2563eb; }}
  * {{ box-sizing:border-box; }}
  body {{ font-family:-apple-system,Segoe UI,Roboto,Helvetica,Arial,sans-serif;
         margin:0; background:var(--bg); color:var(--fg); line-height:1.5; }}
  header {{ background:#0f172a; color:#fff; padding:28px 40px; }}
  header h1 {{ margin:0 0 4px; font-size:22px; }}
  header .sub {{ color:#94a3b8; font-size:13px; }}
  main {{ max-width:1040px; margin:0 auto; padding:28px 24px 80px; }}
  h2 {{ margin-top:36px; font-size:18px; border-bottom:2px solid #e2e8f0; padding-bottom:6px; }}
  h3 {{ margin:0 0 8px; font-size:14px; color:var(--accent); }}
  .cards {{ display:grid; grid-template-columns:repeat(auto-fit,minmax(220px,1fr)); gap:14px; }}
  .card {{ background:#fff; border:1px solid #e2e8f0; border-radius:10px; padding:14px 16px; }}
  table {{ border-collapse:collapse; width:100%; font-size:13px; }}
  table.kv td {{ padding:3px 0; }}
  table.kv td.num, table.grid td.num {{ text-align:right; font-variant-numeric:tabular-nums; font-weight:600; }}
  table.grid {{ background:#fff; border:1px solid #e2e8f0; border-radius:10px; overflow:hidden; }}
  table.grid th, table.grid td {{ padding:8px 12px; border-bottom:1px solid #eef2f7; text-align:left; }}
  table.grid th {{ background:#f1f5f9; font-size:12px; text-transform:uppercase; letter-spacing:.04em; color:var(--muted); }}
  .legend {{ font-size:12px; margin-top:8px; color:var(--muted); }}
  .toc a {{ color:var(--accent); text-decoration:none; margin-right:16px; font-size:13px; }}
  .note {{ background:#eff6ff; border-left:4px solid var(--accent); padding:10px 14px; border-radius:6px;
           font-size:13px; color:#1e3a8a; margin:14px 0; }}
  footer {{ color:var(--muted); font-size:12px; text-align:center; padding:24px; }}
</style></head>
<body>
<header>
  <h1>{html.escape(title)}</h1>
  <div class="sub">{html.escape(result.symbol)} &middot; {start} &rarr; {end}
     &middot; {result.bars} bars &middot; generated {generated}</div>
</header>
<main>
  <div class="toc">
    <a href="#summary">Summary</a><a href="#equity">Equity</a>
    <a href="#metrics">Metrics</a><a href="#benchmarks">Benchmarks</a>
    <a href="#rejections">Rejections</a><a href="#config">Config</a>
  </div>

  <h2 id="summary">Executive Summary</h2>
  <div class="note">
    Final equity <b>{_fmt(metrics.get("final_equity"), money=True)}</b>
    ({_fmt(metrics.get("total_return"), pct=True)} total return) over {result.bars} bars,
    across <b>{_fmt(metrics.get("n_trades"))}</b> closed trades.
    Max drawdown from replay marks <b>{_fmt(metrics.get("max_drawdown"), pct=True)}</b>;
    Sharpe <b>{_fmt(metrics.get("sharpe"))}</b>;
    Deflated Sharpe <b>{_fmt(metrics.get("deflated_sharpe"), pct=True)}</b>.
    {"<b style='color:#dc2626'>Position was liquidated during the run.</b>" if metrics.get("liquidated") else ""}
  </div>

  <h2 id="equity">Equity Curve</h2>
  {chart}

  <h2 id="metrics">Performance Metrics</h2>
  <div class="cards">{cards}</div>

  {_benchmarks_table(metrics, benchmarks)}
  {_rejections_table(result.rejections)}
  {cfg_rows}
</main>
<footer>Generated by gridlab. Backtest results are not investment advice;
past performance does not guarantee future results.</footer>
</body></html>"""


def write_html_report(path: str, result, metrics: dict, **kwargs) -> str:
    html_str = render_html_report(result, metrics, **kwargs)
    with open(path, "w", encoding="utf-8") as f:
        f.write(html_str)
    return path
