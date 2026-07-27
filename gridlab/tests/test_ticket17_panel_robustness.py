from __future__ import annotations

from gridlab.research.panel_robustness import panel_regime_adverse_evidence


def test_ticket17_evidence_covers_panel_regimes_states_and_stress() -> None:
    evidence = panel_regime_adverse_evidence({"symbol": "BTCEUR"})

    assert evidence["schema"] == "panel-regime-adverse-evidence/v1"
    assert len(evidence["panel"]["symbols"]) == 5
    assert evidence["panel"]["proposed_symbol"] in evidence["panel"]["symbols"]
    assert evidence["panel"]["breadth_rule"]["passed"] is True
    assert len(evidence["regimes"]["cells"]) == 9
    assert len(evidence["adaptation"]["states"]) == 5
    assert evidence["regimes"]["analytical_cells_separate_from_adaptation_states"] is True
    assert evidence["gates"]["positive_regime_cells"]["actual"] >= 5
    assert evidence["gates"]["sideways_aggregate"]["passed"] is True
    assert {item["name"] for item in evidence["stress"]["settings"]} == {
        "fee", "aggressive_execution_cost", "participation_queue", "latency", "combined"
    }
    assert evidence["stress"]["combined"]["positive"] is True
    assert evidence["stress"]["combined"]["terminal_stop"] is False


def test_ticket17_evidence_is_reproducible_and_keeps_gates_separate() -> None:
    first = panel_regime_adverse_evidence({"symbol": "ETHEUR"})
    second = panel_regime_adverse_evidence({"symbol": "ETHEUR"})

    assert first == second
    assert first["identity"]["artifact_id"] == first["identity"]["report_id"]
    assert "flow_adjusted_total_result" in first["economics"]
    assert "positive_realized_paired_cycle_evidence" in first["economics"]
    assert first["adaptation"]["downtrend_no_chase"]["passed"] is True
    assert first["adaptation"]["uncertain_evidence_freeze"]["passed"] is True
    assert first["concentration"]["one_symbol_or_interval_dominates"] is False

