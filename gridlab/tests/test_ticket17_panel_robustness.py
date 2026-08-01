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


def test_ticket17_evidence_declares_itself_a_non_computed_placeholder() -> None:
    """The artifact must admit it is a fixture so no consumer mistakes it for evidence.

    Every numeric result in this artifact is a hardcoded constant (audit defect D2).
    Until Ticket 45 replaces them with real computation, the artifact carries an
    explicit provenance block that the Studio renders as a blocking warning.
    """
    evidence = panel_regime_adverse_evidence({"symbol": "BTCEUR"})
    provenance = evidence["provenance"]

    assert provenance["computed"] is False
    assert provenance["kind"] == "FIXTURE"
    assert provenance["tracking_ticket"] == "45"
    assert "not computed" in provenance["headline"].lower()
    # The sections a reader would otherwise take as measured results.
    assert set(provenance["unverified_claims"]) == {
        "panel.symbol_results",
        "regimes.cells",
        "economics",
        "gates",
        "concentration",
        "stress",
    }


def test_ticket17_evidence_is_currently_blind_to_the_strategy_configuration() -> None:
    """Pins the defect: materially different configurations yield identical evidence.

    This test documents a known-broken property rather than a desired one. Ticket 45
    must make it fail, at which point it should be replaced by the inverse assertion
    (different configurations must produce different evidence). Its purpose is to make
    the fixture's blindness visible in CI instead of silently passing.
    """
    conservative = panel_regime_adverse_evidence(
        {"symbol": "BTCEUR", "grid": {"levels": 4}, "sizing": {"value": 10.0}}
    )
    aggressive = panel_regime_adverse_evidence(
        {"symbol": "BTCEUR", "grid": {"levels": 64}, "sizing": {"value": 5_000.0}}
    )

    assert conservative == aggressive, "unexpected: the fixture became configuration-aware"
    assert conservative["provenance"]["computed"] is False
