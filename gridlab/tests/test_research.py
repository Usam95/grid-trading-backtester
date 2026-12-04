"""Research tooling: grid search, walk-forward, Monte Carlo, and the facade."""
from __future__ import annotations

import json

import pytest

from gridlab.api.facade import (
    BacktestSpec,
    _build_config,
    _research_projection_accounting,
    run_backtest,
)
from gridlab.research.grid_search import ParamSpace, grid_search
from gridlab.research.monte_carlo import monte_carlo, monte_carlo_trades
from gridlab.research.walk_forward import walk_forward


BASE_SPEC = {
    "symbol": "T", "initial_cash": 10_000.0,
    "grid": {"levels": 10, "lower": 85.0, "upper": 115.0, "direction": "long"},
    "sizing": {"mode": "fixed_quote", "value": 80.0},
    "data": {"kind": "synthetic", "n": 600, "regime": "range", "seed": 3},
}


def test_run_backtest_is_json_serializable():
    out = run_backtest(BASE_SPEC)
    # Must serialize cleanly for a frontend/API.
    s = json.dumps(out)
    assert isinstance(s, str)
    assert "metrics" in out and "benchmarks" in out and "equity_curve" in out


def test_run_backtest_with_report_embeds_html():
    out = run_backtest(BASE_SPEC, with_report=True)
    assert out["html_report"].startswith("<!DOCTYPE html>")
    assert "Equity Curve" in out["html_report"]


def test_grid_search_ranks_and_sets_n_trials():
    space = ParamSpace({"grid.levels": [6, 10], "sizing.value": [50.0, 100.0]})
    ranked = grid_search(BASE_SPEC, space, objective="total_return")
    assert len(ranked) == 4
    # Sorted best-first by objective.
    scores = [r["score"] for r in ranked]
    assert scores == sorted(scores, reverse=True)
    # n_trials propagated -> deflated sharpe present in metrics.
    assert "deflated_sharpe" in ranked[0]["metrics"]


def test_monte_carlo_trades_distribution():
    out = run_backtest(BASE_SPEC)
    pnls = [t["pnl"] for t in out["trades"]]
    if not pnls:
        pytest.skip("no trades to resample")
    mc = monte_carlo_trades(pnls, 10_000.0, n_sims=500, seed=0)
    assert mc["n_sims"] == 500
    assert "p5" in mc["final_return"] and "p95" in mc["final_return"]
    assert 0.0 <= mc["prob_loss"] <= 1.0


def test_monte_carlo_dispatcher_returns_method():
    out = run_backtest(BASE_SPEC)
    mc = monte_carlo(out, 10_000.0, method="returns", n_sims=300)
    assert mc["method"] == "returns"


def test_walk_forward_reports_oos():
    space = ParamSpace({"grid.levels": [8, 12]})
    wf = walk_forward(BASE_SPEC, space, n_splits=3, objective="total_return")
    assert wf["summary"]["n_folds"] >= 1
    for fold in wf["folds"]:
        assert "is_score" in fold and "oos_score" in fold


def test_research_projection_uses_configured_assets_and_binds_them_to_identity():
    configured = BacktestSpec.from_dict(
        {
            "symbol": "BTCUSDT",
            "base_asset": "BTC",
            "quote_asset": "USDC",
            "data": {
                "kind": "synthetic",
                "base_asset": "BTC",
                "quote_asset": "USDC",
            },
        }
    )
    accounting = _research_projection_accounting(configured, _build_config(configured))
    assert accounting is not None
    assert accounting.context.base_asset == "BTC"
    assert accounting.context.quote_asset == "USDC"

    different_quote = BacktestSpec.from_dict(
        {
            "symbol": "BTCUSDT",
            "base_asset": "BTC",
            "quote_asset": "USDT",
            "data": {"kind": "synthetic"},
        }
    )
    different_accounting = _research_projection_accounting(
        different_quote, _build_config(different_quote)
    )
    assert different_accounting is not None
    assert accounting.context.run_id != different_accounting.context.run_id


def test_research_projection_rejects_conflicting_declared_asset_metadata():
    conflicting = BacktestSpec.from_dict(
        {
            "symbol": "BTCUSDT",
            "base_asset": "BTC",
            "quote_asset": "USDC",
            "data": {
                "kind": "synthetic",
                "symbol_metadata": {"base_asset": "BTC", "quote_asset": "USDT"},
            },
        }
    )
    with pytest.raises(ValueError, match="conflicting quote_asset identities"):
        _research_projection_accounting(conflicting, _build_config(conflicting))


def test_research_projection_preserves_legacy_usdt_defaults():
    legacy = BacktestSpec.from_dict(
        {"symbol": "BTCUSDT", "data": {"kind": "synthetic"}}
    )
    accounting = _research_projection_accounting(legacy, _build_config(legacy))
    assert accounting is not None
    assert accounting.context.base_asset == "BTC"
    assert accounting.context.quote_asset == "USDT"


def test_run_backtest_binds_explicit_assets_to_paired_cycle_evidence():
    spec = {
        **BASE_SPEC,
        "symbol": "BTCUSDT",
        "base_asset": "BTC",
        "quote_asset": "USDC",
    }
    result = run_backtest(spec, include_paired_cycle_evidence=True)
    expected_spec = BacktestSpec.from_dict(spec)
    expected_accounting = _research_projection_accounting(
        expected_spec, _build_config(expected_spec)
    )

    assert expected_accounting is not None
    assert result["paired_cycle_provenance"]["available"] is True
    assert (
        result["paired_cycle_provenance"]["run_id"]
        == expected_accounting.context.run_id
    )
