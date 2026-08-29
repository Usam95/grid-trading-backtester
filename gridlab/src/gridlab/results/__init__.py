"""Results: metrics, benchmarks, and the standalone HTML report renderer."""

from gridlab.results.metrics import compute_metrics, MetricRegistry
from gridlab.results.benchmarks import buy_and_hold, dca_benchmark
from gridlab.results.report import render_html_report, write_html_report

__all__ = [
    "compute_metrics",
    "MetricRegistry",
    "buy_and_hold",
    "dca_benchmark",
    "render_html_report",
    "write_html_report",
]
