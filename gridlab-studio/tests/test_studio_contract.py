from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from backend.app import app
from backend.studio_runs import SqliteStudioRunStore, studio_run_store
from backend.schemas import RegimeActionPolicySpec
from pydantic import ValidationError


SMALL_SPEC = {
    "symbol": "TESTUSDT",
    "market_type": "spot",
    "initial_cash": 10_000.0,
    "grid": {
        "levels": 8,
        "lower": 90.0,
        "upper": 110.0,
        "spacing": "geometric",
        "direction": "neutral",
    },
    "sizing": {"mode": "fixed_quote", "value": 50.0},
    "data": {
        "kind": "synthetic",
        "n": 100,
        "start_price": 100.0,
        "seed": 7,
        "sigma": 0.01,
        "regime": "range",
    },
}


@contextmanager
def _client(database: Path) -> Iterator[TestClient]:
    def override_store() -> Iterator[SqliteStudioRunStore]:
        with SqliteStudioRunStore(database) as store:
            yield store

    app.dependency_overrides[studio_run_store] = override_store
    try:
        with TestClient(app) as client:
            yield client
    finally:
        app.dependency_overrides.clear()


def test_typed_studio_executes_and_retrieves_a_durable_backtest(tmp_path: Path) -> None:
    with _client(tmp_path / "studio.sqlite3") as client:
        response = client.post(
            "/api/studio/backtests",
            json={"spec": SMALL_SPEC, "options": {"include_trades": True}},
        )

        assert response.status_code == 201, response.text
        run = response.json()
        assert run["status"] == "completed"
        assert run["specification"] == {**SMALL_SPEC, "n_trials": 1}
        assert run["result"]["symbol"] == "TESTUSDT"
        assert (
            run["result"]["metrics"]["total_return"]
            == run["primary_result"]["net_return"]
        )
        assert run["primary_result"]["final_equity"] > 0
        assert run["primary_result"]["completed_trades"] >= 0

        retrieved = client.get(f"/api/studio/backtests/{run['id']}")
        assert retrieved.status_code == 200
        assert retrieved.json() == run


def test_typed_studio_run_survives_store_reopen(tmp_path: Path) -> None:
    database = tmp_path / "studio.sqlite3"
    with _client(database) as first_client:
        created = first_client.post(
            "/api/studio/backtests", json={"spec": SMALL_SPEC}
        ).json()

    with _client(database) as second_client:
        retrieved = second_client.get(f"/api/studio/backtests/{created['id']}")

        assert retrieved.status_code == 200
        assert retrieved.json()["specification"] == {**SMALL_SPEC, "n_trials": 1}
        assert retrieved.json()["result"] == created["result"]


def test_typed_studio_contract_is_explicit_in_openapi() -> None:
    schema = app.openapi()
    create = schema["paths"]["/api/studio/backtests"]["post"]
    read = schema["paths"]["/api/studio/backtests/{run_id}"]["get"]

    assert create["responses"]["201"]["content"]["application/json"]["schema"] == {
        "$ref": "#/components/schemas/StudioBacktestRun"
    }
    assert read["responses"]["200"]["content"]["application/json"]["schema"] == {
        "$ref": "#/components/schemas/StudioBacktestRun"
    }
    primary = schema["components"]["schemas"]["StudioPrimaryResult"]["properties"]
    assert set(primary) == {
        "net_return",
        "final_equity",
        "max_drawdown",
        "completed_trades",
        "fees_paid",
        "verdict",
    }


def test_typed_studio_configuration_exposes_only_the_migrated_static_spot_path() -> (
    None
):
    with TestClient(app) as client:
        response = client.get("/api/studio/configuration")

    assert response.status_code == 200
    configuration = response.json()
    assert configuration["spacing"] == ["geometric", "arithmetic"]
    assert configuration["data_regimes"] == ["range", "trend", "random"]
    assert configuration["default_spec"]["market_type"] == "spot"
    assert configuration["default_spec"]["grid"]["direction"] == "neutral"
    assert configuration["default_spec"]["sizing"]["mode"] == "fixed_quote"


def test_studio_configuration_exposes_canonical_regime_action_options() -> None:
    with TestClient(app) as client:
        response = client.get("/api/studio/configuration")

    assert response.status_code == 200, response.text
    options = response.json()["action_options"]
    assert [option["key"] for option in options] == [
        "hold",
        "exposure_increasing_buy",
        "exposure_increasing_sell",
        "reduce_only_sell",
    ]
    assert all(
        option["label"] and option["description"] and option["category"]
        for option in options
    )


def test_regime_action_policy_rejects_unknown_action() -> None:
    with pytest.raises(ValidationError, match="nonexistent_action"):
        RegimeActionPolicySpec(
            uncertain_allowed_actions=["hold", "nonexistent_action"]
        )


def test_canonical_adaptive_contract_is_exact_typed_and_deterministic() -> None:
    request = {
        "symbol": "BTCEUR",
        "decision_time": "2025-01-02T00:00:00Z",
        "trend": "0.0000",
        "volatility": "0.0100",
        "reference_price": "100.00",
        "complete": True,
        "evidence_quality": "ADMITTED",
    }
    with TestClient(app) as client:
        first = client.post("/api/studio/canonical-adaptive", json=request)
        second = client.post("/api/studio/canonical-adaptive", json=request)
        incomplete = client.post(
            "/api/studio/canonical-adaptive",
            json={
                **request,
                "complete": False,
                "evidence_quality": "INCOMPLETE",
            },
        )

    assert first.status_code == 200, first.text
    assert second.json() == first.json()
    payload = first.json()
    assert payload["configuration"]["configuration_id"].startswith("sha256:")
    assert payload["observation"]["observation_id"].startswith("sha256:")
    assert payload["observation"]["event_id"].startswith("sha256:")
    assert payload["decision"]["adaptation_state"] == "RANGE_NORMAL"
    assert payload["derived_plan"]["epoch_id"].startswith("sha256:")
    assert payload["activation"]["lifecycle"] == "BOOTSTRAPPING"
    assert payload["activation"]["ladder_placement_allowed"] is False
    assert payload["activation"]["activation_pending"] is False
    assert payload["activation"]["automatically_armed"] is False
    assert payload["activation"]["replay_fingerprint"].startswith("sha256:")
    assert (
        payload["activation"]["post_only_retry_policy"]["order_type"] == "LIMIT_MAKER"
    )
    assert payload["activation"]["post_only_retry_policy"]["max_attempts"] == 3
    assert payload["activation"]["rule_fee_contract"]["contract_id"].startswith(
        "sha256:"
    )
    assert payload["activation"]["admission_assessment"]["total_order_count"] == 5
    assert payload["activation"]["adjacent_cycle_economics"]
    assert (
        payload["activation"]["principal_feasibility"]["points"][0]["principal"][
            "value"
        ]
        == "10"
    )
    assert payload["derived_plan"]["lower"]["value"] == "96.000000"
    assert payload["derived_plan"]["upper"]["value"] == "104.000000"
    assert (
        payload["derived_plan"]["maximum_planned_inventory"]["kind"] == "base_quantity"
    )
    assert (
        payload["derived_plan"]["bootstrap_obligation"]["gross_base_required"]["kind"]
        == "base_quantity"
    )
    assert payload["configuration"]["operator_inputs"]["maker_fee"] == {
        "kind": "fee_rate",
        "value": "0.0010",
    }
    assert payload["legacy_comparison"]["bounded_bars"] == 120
    assert payload["legacy_comparison"]["legacy_adaptive"] is True
    assert payload["legacy_comparison"]["legacy_spacing"] == "geometric"
    assert payload["legacy_comparison"]["effective_atr_multiplier"] == "2.0"
    assert payload["legacy_comparison"]["cancelled_orders"] > 0
    assert len(payload["legacy_comparison"]["semantic_differences"]) == 5
    assert incomplete.status_code == 200
    assert incomplete.json()["decision"]["adaptation_state"] == "UNCERTAIN"
    assert incomplete.json()["decision"]["intent"] == "FROZEN"
    assert incomplete.json()["activation"]["lifecycle"] == "REJECTED"
    assert incomplete.json()["activation"]["activation_pending"] is False
    assert incomplete.json()["activation"]["automatically_armed"] is False
    assert incomplete.json()["derived_plan"] is None


def test_safety_posture_contract_is_typed_separate_and_deterministic() -> None:
    with TestClient(app) as client:
        first = client.get("/api/studio/safety-posture")
        second = client.get("/api/studio/safety-posture")

    assert first.status_code == 200, first.text
    assert first.json() == second.json()
    payload = first.json()
    assert payload["safety"]["posture"] == "REDUCE_ONLY"
    assert payload["lifecycle"] == {
        "grid_lifecycle": "RANGE_EXHAUSTED",
        "adaptation_state": "TREND_DOWN",
        "epoch_transition_state": "IDLE",
        "runtime_lifecycle": "OPERATING",
        "reconciliation_state": "RECONCILED",
    }
    assert len(payload["freshness"]) == 5
    assert payload["venue"]["condition"] == "DELISTING"
    assert payload["venue"]["wind_down_deadline"] == "2025-01-09T12:00:00Z"
    assert payload["safety"]["placement_allowed"] is False
    assert payload["safety"]["downward_bound_shift_allowed"] is False
    assert payload["fingerprint"].startswith("sha256:")
    schema = app.openapi()
    assert schema["paths"]["/api/studio/safety-posture"]["get"]["responses"]["200"][
        "content"
    ]["application/json"]["schema"] == {
        "$ref": "#/components/schemas/SafetyPosturePresentation"
    }


def test_operator_control_contract_is_typed_and_identifies_projection_basis() -> None:
    with TestClient(app) as client:
        first = client.get("/api/studio/operator-controls")
        second = client.get("/api/studio/operator-controls")

    assert first.status_code == 200, first.text
    assert first.json() == second.json()
    payload = first.json()
    assert payload["projection"]["transition_state"] == "ACTIVATION_PENDING"
    assert payload["projection"]["posture"] == "NORMAL"
    assert payload["inventory_basis"] == {
        "basis_id": payload["pause"]["inventory_basis_id"],
        "source": "reconciliation-ledger",
        "base_asset": "BTC",
        "quantity": {"kind": "base_quantity", "value": "0.80000000"},
        "authoritative": True,
        "reconciled_at": "2025-01-02T12:05:00Z",
    }
    assert payload["pause"]["availability"] == "LATCHED"
    assert payload["pause"]["retained_obligation_ids"]
    assert payload["resume"]["availability"] == "BLOCKED"
    assert payload["operator_stop"]["selected_disposition"] == "DISPOSE"
    assert payload["terminal"]["state"] == "DISPOSED"
    assert len(payload["terminal"]["waves"]) == 2
    assert {
        case["case_name"] for case in payload["terminal"]["golden_replay_cases"]
    } == {
        "GAP_THROUGH",
        "PARTIAL_DISPOSAL",
        "REJECTION",
        "UNKNOWN_OUTCOME",
        "ATTEMPT_EXHAUSTION",
        "RESIDUAL_HOLDINGS",
    }
    schema = app.openapi()
    assert schema["paths"]["/api/studio/operator-controls"]["get"]["responses"]["200"][
        "content"
    ]["application/json"]["schema"] == {
        "$ref": "#/components/schemas/OperatorControlsPresentation"
    }


def test_epoch_transition_contract_reports_progress_gates_and_refusals() -> None:
    with TestClient(app) as client:
        nominal = client.get("/api/studio/epoch-transition")
        expired = client.get("/api/studio/epoch-transition?scenario=expired")

    assert nominal.status_code == 200, nominal.text
    payload = nominal.json()
    assert payload["phase"] == "BOOTSTRAPPING"
    assert payload["active_epoch_id"].startswith("sha256:")
    assert payload["proposed_epoch_id"].startswith("sha256:")
    assert payload["evidence"]["adaptation_state"] == "RANGE_HIGH_VOLATILITY"
    assert payload["permissions"] == {
        "placement_allowed": False,
        "replacement_allowed": False,
        "cancellation_allowed": True,
        "reconciliation_allowed": True,
        "inventory_reduction_allowed": True,
    }
    assert payload["inventory_basis"]["authoritative"] is True
    assert payload["replacement_activation"]["lifecycle"] == "BOOTSTRAPPING"
    assert payload["replacement_activation"]["admission_context"]["still_effective_order_count"] == 2
    assert any(
        step["phase"] == "OLD_EXPOSURE_BLOCKED" and step["status"] == "COMPLETED"
        for step in payload["progress"]
    )
    assert payload["refusal_reason"] is None

    assert expired.status_code == 200, expired.text
    refused = expired.json()
    assert refused["phase"] == "ACTIVE"
    assert refused["refusal_reason"] == "transition_expired"
    assert refused["proposed_epoch_id"] is None
    assert next(gate for gate in refused["gates"] if gate["name"] == "expiry")["reason"] == (
        "transition_expired"
    )
    schema = app.openapi()
    assert schema["paths"]["/api/studio/epoch-transition"]["get"]["responses"]["200"][
        "content"
    ]["application/json"]["schema"] == {
        "$ref": "#/components/schemas/EpochTransitionPresentation"
    }


def test_initial_epoch_contract_supports_arithmetic_and_blocks_boundaries() -> None:
    request = {
        "symbol": "BTCEUR",
        "decision_time": "2025-01-02T00:00:00Z",
        "trend": "0.0000",
        "volatility": "0.0100",
        "reference_price": "100.00",
        "activation_price": "100.00",
        "complete": True,
        "evidence_quality": "ADMITTED",
        "spacing": "ARITHMETIC",
    }
    with TestClient(app) as client:
        arithmetic = client.post("/api/studio/canonical-adaptive", json=request)
        boundary = client.post(
            "/api/studio/canonical-adaptive",
            json={**request, "activation_price": "96.00"},
        )

    assert arithmetic.status_code == 200, arithmetic.text
    payload = arithmetic.json()
    assert payload["configuration"]["spacing"] == "ARITHMETIC"
    assert [rung["role"] for rung in payload["derived_plan"]["quantized_rungs"]] == [
        "BUY",
        "BUY",
        "INACTIVE",
        "SELL",
        "SELL",
    ]
    assert boundary.status_code == 200
    assert boundary.json()["activation"]["lifecycle"] == "REJECTED"
    assert boundary.json()["derived_plan"] is None


def test_complete_bootstrap_evidence_activates_without_changing_epoch_identity() -> (
    None
):
    request = {
        "symbol": "BTCEUR",
        "decision_time": "2025-01-02T00:00:00Z",
        "trend": "0.0000",
        "volatility": "0.0100",
        "reference_price": "100.00",
        "activation_price": "100.00",
        "complete": True,
        "evidence_quality": "ADMITTED",
    }
    with TestClient(app) as client:
        pending = client.post("/api/studio/canonical-adaptive", json=request).json()
        required = pending["derived_plan"]["bootstrap_obligation"]["net_base_required"][
            "value"
        ]
        active = client.post(
            "/api/studio/canonical-adaptive",
            json={
                **request,
                "bootstrap_complete": True,
                "bootstrap_confirmed_base": required,
                "bootstrap_evidence_id": "sha256:" + "b" * 64,
            },
        )

    assert active.status_code == 200, active.text
    payload = active.json()
    assert payload["activation"]["lifecycle"] == "ACTIVE"
    assert payload["activation"]["ladder_placement_allowed"] is True
    assert payload["derived_plan"]["epoch_id"] == pending["derived_plan"]["epoch_id"]


def test_canonical_adaptive_contract_rejects_invalid_rule_contracts_and_reports_feasibility() -> (
    None
):
    request = {
        "decision_time": "2025-01-02T00:00:00Z",
        "symbol_status": "SUSPENDED",
        "maximum_quantity": "0.10000",
    }
    with TestClient(app) as client:
        suspended = client.post("/api/studio/canonical-adaptive", json=request)
        quantity = client.post(
            "/api/studio/canonical-adaptive",
            json={
                "decision_time": "2025-01-02T00:00:00Z",
                "maximum_quantity": "0.10000",
            },
        )

    assert suspended.status_code == 200, suspended.text
    assert (
        suspended.json()["activation"]["gates"][-1]["reason"]
        == "venue_rules_symbol_suspended"
    )
    assert quantity.status_code == 200, quantity.text
    assert quantity.json()["activation"]["gates"][-1]["reason"] == (
        "quantized_obligation_above_maximum_quantity"
    )
    assert any(
        not point["feasible"]
        for point in quantity.json()["activation"]["principal_feasibility"]["points"]
    )


def test_canonical_adaptive_boundary_rejects_ambiguous_numeric_payloads() -> None:
    with TestClient(app) as client:
        binary_float = client.post(
            "/api/studio/canonical-adaptive",
            json={
                "decision_time": "2025-01-02T00:00:00Z",
                "trend": 0.01,
            },
        )
        exponent = client.post(
            "/api/studio/canonical-adaptive",
            json={
                "decision_time": "2025-01-02T00:00:00Z",
                "trend": "1e-2",
            },
        )
        future = client.post(
            "/api/studio/canonical-adaptive",
            json={
                "decision_time": "2025-01-01T00:00:00Z",
                "trend": "0.0000",
            },
        )
        wrong_quote = client.post(
            "/api/studio/canonical-adaptive",
            json={
                "symbol": "BTCUSDT",
                "decision_time": "2025-01-01T00:00:00Z",
            },
        )

    assert binary_float.status_code == 422
    assert exponent.status_code == 422
    assert future.status_code == 200
    assert wrong_quote.status_code == 422


def test_typed_studio_is_default_and_legacy_frontend_is_sealed(
    monkeypatch,
    tmp_path: Path,
) -> None:
    monkeypatch.setenv("GRIDLAB_STUDIO_DATABASE", str(tmp_path / "studio.sqlite3"))
    monkeypatch.delenv("GRIDLAB_ENABLE_LEGACY_STUDIO", raising=False)
    with TestClient(app) as client:
        typed = client.get("/studio/")
        root = client.get("/", follow_redirects=False)
        sealed_legacy = client.get("/legacy/")
        sealed_legacy_asset = client.get("/legacy/js/app.js")

    assert typed.status_code == 200
    assert "Gridlab Operator Studio" in typed.text
    assert root.status_code == 307
    assert root.headers["location"] == "/studio/"
    assert sealed_legacy.status_code == 404
    assert sealed_legacy_asset.status_code == 404

    monkeypatch.setenv("GRIDLAB_ENABLE_LEGACY_STUDIO", "1")
    with TestClient(app) as client:
        deliberate_legacy = client.get("/legacy/")

    assert deliberate_legacy.status_code == 200
    assert "gridlab studio" in deliberate_legacy.text.lower()
