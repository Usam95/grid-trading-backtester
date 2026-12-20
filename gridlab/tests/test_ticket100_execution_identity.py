from __future__ import annotations

from dataclasses import asdict, replace

from gridlab.api.facade import run_backtest
from gridlab.engine.compiled import ExecutionProvenance
from gridlab.execution.exchange_rules import preset as exchange_rules_preset
from gridlab.research import execution_policy
from gridlab.research.execution_identity import (
    execution_configuration_identity,
    execution_configuration_payload,
)
from gridlab.research.panel_robustness import _execution_identity as panel_execution_identity


def _identity(spec: dict) -> str:
    return execution_configuration_identity(
        spec,
        development_dataset_identity="development-dataset",
        interval="1m",
    )


def test_qualification_claim_is_bound_separately_from_execution_identity() -> None:
    execution = {"symbol": "BTCUSDT", "grid": {"levels": 8}}
    claimed = {
        **execution,
        "qualification_track": "symbol_specific",
        "qualification_policy_id": "candidate-qualification-policy/v1",
    }
    assert _identity(execution) == _identity(claimed)
    assert _identity(execution) != _identity({**claimed, "grid": {"levels": 9}})


def test_execution_identity_resolves_defaults_and_equivalent_venue_rules() -> None:
    omitted = {"symbol": "BTCUSDT", "grid": {"levels": 8}}
    explicit_defaults = {
        **omitted,
        "fees": {"maker": 0.0002, "taker": 0.0005, "buy_fee_asset": "quote"},
        "slippage": {"spread_frac": 0.0, "impact_frac": 0.0005},
        "fill": {
            "mode": "conservative",
            "fill_on_touch": True,
            "fill_gaps_at_open": True,
            "participation": None,
        },
        "venue": "",
        "exchange_rules": asdict(exchange_rules_preset("", "BTCUSDT")),
    }
    integer_zero_defaults = {
        **omitted,
        "fees": {"maker": 0.0002, "taker": 0.0005, "buy_fee_asset": "quote"},
        "slippage": {"spread_frac": 0, "impact_frac": 0.0005},
        "fill": {
            "mode": "conservative",
            "fill_on_touch": True,
            "fill_gaps_at_open": True,
            "participation": None,
        },
        "exchange_rules": {
            "enabled": False,
            "tick_size": 0,
            "step_size": 0,
            "min_qty": 0,
            "min_notional": 0,
        },
    }
    venue_preset = {**omitted, "venue": "binance"}
    explicit_venue_rules = {
        **omitted,
        "exchange_rules": asdict(exchange_rules_preset("binance", "BTCUSDT")),
    }

    assert _identity(omitted) == _identity(explicit_defaults)
    assert _identity(omitted) == _identity(integer_zero_defaults)
    assert _identity(venue_preset) == _identity(explicit_venue_rules)

    payload = execution_configuration_payload(
        omitted,
        development_dataset_identity="development-dataset",
        interval="1m",
    )
    assert payload["execution_policy"]["semantics_version"] == (
        execution_policy.EXECUTION_SEMANTICS_VERSION
    )
    assert payload["execution_policy"]["fill_mode"] == "conservative"
    assert payload["execution_policy"]["default_fill_assumptions"] == {
        "fill_on_touch": True,
        "fill_gaps_at_open": True,
        "participation": None,
    }
    assert payload["execution_policy"]["limit_fill_on_touch"] is True
    assert payload["execution_policy"]["favorable_limit_gap_fill"] == "candle_open"
    assert payload["execution_policy"]["participation_cap"] == "unlimited"
    assert payload["execution_policy"]["stop_market_gap_reference"].startswith(
        "first_tradable_candle_open"
    )
    assert payload["execution_policy"]["spot_exit_policy"].startswith("exit_priority")
    assert payload["execution_policy"]["spot_reduce_only_quantity_policy"].startswith(
        "floor_sell_quantity"
    )
    assert payload["execution_policy"]["effective_configuration"]["fill"] == {
        "mode": "conservative",
        "fill_on_touch": True,
        "fill_gaps_at_open": True,
        "participation": None,
    }

    stressed_payload = execution_configuration_payload(
        {"symbol": "BTCUSDT", "fill": {"fill_on_touch": False}},
        development_dataset_identity="development-dataset",
        interval="1m",
    )
    assert stressed_payload["execution_policy"]["limit_fill_on_touch"] is False


def test_panel_execution_identity_uses_shared_execution_identity() -> None:
    spec = {"symbol": "BTCUSDT", "grid": {"levels": 8}}

    assert panel_execution_identity(spec) == execution_configuration_identity(
        spec,
        development_dataset_identity=None,
    )


def test_effective_fill_cost_and_venue_changes_invalidate_identity() -> None:
    baseline = {"symbol": "BTCUSDT", "grid": {"levels": 8}}
    variants = (
        {**baseline, "fill": {"fill_on_touch": False}},
        {**baseline, "fill": {"fill_gaps_at_open": False}},
        {**baseline, "fill": {"participation": 0.25}},
        {**baseline, "fees": {"maker": 0.001}},
        {**baseline, "slippage": {"impact_frac": 0.001}},
        {**baseline, "venue": "binance"},
        {
            **baseline,
            "exchange_rules": {"enabled": True, "step_size": 0.0001},
        },
    )

    assert all(_identity(variant) != _identity(baseline) for variant in variants)


def test_semantics_version_invalidates_identity(monkeypatch) -> None:
    spec = {"symbol": "BTCUSDT", "grid": {"levels": 8}}
    original = _identity(spec)

    monkeypatch.setattr(
        execution_policy,
        "EXECUTION_SEMANTICS_VERSION",
        execution_policy.EXECUTION_SEMANTICS_VERSION + "-test-revision",
    )

    assert _identity(spec) != original


def test_engine_backend_selection_stays_out_of_semantic_identity() -> None:
    spec = {"symbol": "BTCUSDT", "grid": {"levels": 8}}
    reference_identity = _identity({**spec, "execution": "reference"})
    compiled_identity = _identity({**spec, "execution": "compiled"})

    reference_provenance = ExecutionProvenance.reference()
    compiled_provenance = replace(
        reference_provenance,
        requested_path="compiled",
        selected_path="compiled",
        kernel_version="test-kernel/v1",
        matcher_strategy="compiled-resting-order-resolution",
    )

    assert reference_identity == compiled_identity
    assert reference_provenance.identity != compiled_provenance.identity
    assert compiled_provenance.as_dict()["selected_path"] == "compiled"
    assert compiled_provenance.as_dict()["kernel_version"] == "test-kernel/v1"

    actual_result = run_backtest(
        {
            "symbol": "BTCUSDT",
            "initial_cash": 250.0,
            "grid": {"levels": 2, "lower": 90.0, "upper": 110.0},
            "data": {"kind": "synthetic", "n": 3, "seed": 1},
            "execution": "reference",
        },
        include_trades=False,
    )
    assert actual_result["execution_provenance"]["selected_path"] == "reference"
    assert actual_result["execution_provenance"]["kernel_version"] is None
