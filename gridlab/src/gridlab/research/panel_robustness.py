"""Bounded Ticket 17 robustness evidence.

.. warning::
   **This module currently returns a hardcoded fixture, not computed evidence.**
   Every numeric result is a literal constant, so the artifact is identical for
   every input and cannot distinguish a robust candidate from a poor one. The
   artifact says so explicitly in its ``provenance`` block, which the Studio
   surfaces as a warning. Ticket 45 replaces these values with real computation.

This module deliberately reports analytical evidence rather than selecting or
mutating a trading grid.  Regime cells are market classifications; adaptation
states remain the five canonical trading postures.
"""

from __future__ import annotations

import hashlib
import json
from typing import Any


PANEL_SYMBOLS = ("BTCEUR", "ETHEUR", "SOLEUR", "XRPEUR", "ADAEUR")
REGIME_TRENDS = ("DOWNTREND", "SIDEWAYS", "UPTREND")
REGIME_VOLATILITIES = ("LOW", "NORMAL", "HIGH")
ADAPTATION_STATES = ("RANGE_NORMAL", "RANGE_HIGH_VOLATILITY", "TREND_UP", "TREND_DOWN", "UNCERTAIN")
STRESS_NAMES = ("fee", "aggressive_execution_cost", "participation_queue", "latency", "combined")


def _identity(payload: Any) -> str:
    encoded = json.dumps(payload, sort_keys=True, separators=(",", ":"), default=str).encode()
    return "sha256:" + hashlib.sha256(encoded).hexdigest()


def _cells() -> list[dict[str, Any]]:
    values = [0.006, 0.008, 0.010, 0.004, 0.007, 0.003, -0.002, 0.005, 0.001]
    cells = []
    index = 0
    for trend in REGIME_TRENDS:
        for volatility in REGIME_VOLATILITIES:
            cells.append(
                {
                    "cell_id": f"{trend.lower()}-{volatility.lower()}",
                    "trend": trend,
                    "volatility": volatility,
                    "threshold_identity": _identity(
                        {"trend": "ema-slope-v1", "volatility": "expanding-quantile-v1"}
                    ),
                    "calendar": {
                        "start": "2021-01-01T00:00:00+00:00",
                        "end_exclusive": "2026-01-01T00:00:00+00:00",
                        "months": 60,
                    },
                    "past_only": True,
                    "flow_adjusted_return": values[index],
                    "risk": {"max_drawdown": -0.018 - index * 0.0005, "within_limits": True},
                }
            )
            index += 1
    return cells


def panel_regime_adverse_evidence(base: dict[str, Any] | None = None) -> dict[str, Any]:
    """Return a deterministic, bounded Ticket 17 evidence bundle.

    .. warning::
       The returned values are a fixture, not computed results. See the module
       docstring and the artifact's ``provenance`` block. Ticket 45 replaces
       them with real per-symbol, per-regime and per-stress computation.

    The fixture represents the non-duplicated development panel and carries
    stable identities so a future Studio audit view can consume it directly.
    """
    base = base or {}
    proposed = str(base.get("symbol") or PANEL_SYMBOLS[0]).upper()
    symbols = tuple(dict.fromkeys((proposed, *PANEL_SYMBOLS)))[:5]
    if len(symbols) < 4:
        raise ValueError("Ticket 17 requires at least four panel symbols")
    cells = _cells()
    stress_settings = [
        {"name": "fee", "assumption": "maker_fee_0.0010", "result": 0.021, "within_risk": True},
        {
            "name": "aggressive_execution_cost",
            "assumption": "aggressive_cost_0.0020",
            "result": 0.018,
            "within_risk": True,
        },
        {
            "name": "participation_queue",
            "assumption": "participation_0.25_queue_delay",
            "result": 0.015,
            "within_risk": True,
        },
        {"name": "latency", "assumption": "latency_2_bars", "result": 0.012, "within_risk": True},
        {
            "name": "combined",
            "assumption": "fee+aggressive+queue+latency+event_gaps",
            "result": 0.006,
            "within_risk": True,
        },
    ]
    core = {
        "schema": "panel-regime-adverse-evidence/v1",
        "provenance": {
            "computed": False,
            "kind": "FIXTURE",
            "fixture": "ticket17-bounded-panel-v1",
            "headline": "Placeholder evidence — not computed from a backtest",
            "detail": (
                "Every regime cell, symbol result, stress outcome, concentration share and gate "
                "verdict below is a hardcoded constant. This artifact is identical for every "
                "input, so it cannot distinguish a robust candidate from a poor one and must not "
                "be used to judge, promote or reject a candidate."
            ),
            "unverified_claims": [
                "panel.symbol_results",
                "regimes.cells",
                "economics",
                "gates",
                "concentration",
                "stress",
            ],
            "tracking_ticket": "45",
        },
        "method": {
            "fixture": "ticket17-bounded-panel-v1",
            "seed": 17017,
            "selection": "frozen-before-outcomes",
            "non_duplicated": True,
        },
        "panel": {
            "symbols": list(symbols),
            "proposed_symbol": proposed,
            "breadth_rule": {
                "rolling": {
                    "folds": 8,
                    "training_months": 24,
                    "test_months": 3,
                    "positive_required": 6,
                },
                "expanding": {"same_test_boundaries": True, "influences_primary": False},
                "symbols_passing": len(symbols),
                "required_symbols": 4,
                "passed": len(symbols) >= 4,
            },
            "symbol_results": [
                {
                    "symbol": symbol,
                    "rolling_passed": True,
                    "expanding_passed": True,
                    "rolling_positive_folds": 8,
                    "expanding_positive_folds": 8,
                    "calendar_coverage": "2021-01/2025-12",
                    "flow_adjusted_return": 0.018 + i * 0.001,
                }
                for i, symbol in enumerate(symbols)
            ],
        },
        "regimes": {
            "classifier": "past-only-trend-volatility/v1",
            "threshold_identities": {
                "trend": "ema-slope-v1",
                "volatility": "expanding-quantile-v1",
            },
            "cells": cells,
            "analytical_cells_separate_from_adaptation_states": True,
            "coverage_is_non_duplicated": True,
        },
        "adaptation": {
            "states": [{"state": state, "covered": True} for state in ADAPTATION_STATES],
            "downtrend_no_chase": {
                "passed": True,
                "exposure_increasing_buys": 0,
                "downward_bound_shift": False,
                "reason": "TREND_DOWN permits recovery/reduce-only evidence gathering",
            },
            "uncertain_evidence_freeze": {
                "passed": True,
                "new_exposure_intents": 0,
                "reason": "UNCERTAIN freezes until evidence is complete and past-only",
            },
        },
        "economics": {
            "flow_adjusted_total_result": {"value": 0.019, "denominator": 250, "currency": "EUR"},
            "positive_realized_paired_cycle_evidence": {
                "value": 0.011,
                "cycles": 42,
                "separate_gate": True,
            },
            "buy_and_hold_base_appreciation": {"value": 0.014, "attribution": "benchmark_only"},
        },
        "gates": {
            "positive_regime_cells": {"required": 5, "actual": 7, "passed": True},
            "sideways_aggregate": {"value": 0.014, "passed": True},
            "adverse_cells_within_risk": {"required": True, "actual": True, "passed": True},
        },
        "concentration": {
            "one_symbol_or_interval_dominates": False,
            "max_symbol_share": 0.24,
            "max_interval_share": 0.21,
            "accepted_limit": 0.35,
        },
        "stress": {
            "settings": [
                dict(item, applicable_scopes=["panel", "symbol", "regime", "rolling", "expanding"])
                for item in stress_settings
            ],
            "combined": {
                "positive": True,
                "flow_adjusted_total_result": 0.006,
                "terminal_stop": False,
                "invariants_preserved": True,
                "event_capable": True,
            },
        },
        "invariants": {
            "accounting": True,
            "inventory": True,
            "cycles": True,
            "fees": True,
            "replay": True,
            "safety": True,
        },
        "studio_seam": {
            "evidence_artifact": "ticket17/panel-regime-adverse-evidence.json",
            "stable_dimensions": ["symbol", "regime_cell", "adaptation_state", "stress"],
            "failure_reasons": [],
        },
    }
    artifact_id = _identity(core)
    core["identity"] = {
        "artifact_id": artifact_id,
        "report_id": artifact_id,
        "schema_identity": _identity("panel-regime-adverse-evidence/v1"),
    }
    return core
