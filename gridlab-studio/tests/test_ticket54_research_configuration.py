from __future__ import annotations

from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace

from fastapi.testclient import TestClient

from backend.app import app
from backend.research_configurations import build_review, _validate_catalogue_coverage
from backend.schemas import ResearchConfigurationPreviewRequest
from backend.studio_runs import SqliteStudioRunStore, studio_run_store


def _client(tmp_path: Path) -> TestClient:
    def override_store():
        with SqliteStudioRunStore(tmp_path / "studio.sqlite3") as store:
            yield store

    app.dependency_overrides[studio_run_store] = override_store
    return TestClient(app)


def test_catalogue_preview_and_immutable_project_configuration(tmp_path: Path) -> None:
    _validate_catalogue_coverage()
    client = _client(tmp_path)
    try:
        project = client.post(
            "/api/studio/research/projects", json={"name": "Regime"}
        ).json()
        catalogue = client.get(
            f"/api/studio/research/projects/{project['id']}/configuration/catalogue"
        )
        assert catalogue.status_code == 200, catalogue.text
        body = catalogue.json()
        assert [group["name"] for group in body["groups"]] == [
            "Core grid",
            "Range adaptation",
            "Regime classifier",
            "Transition policy",
            "State action policy",
            "Sizing and bootstrap",
            "Costs and execution",
            "Risk and constraints",
            "Venue rules",
        ]
        assert len(body["fields"]) == 61
        assert any(
            field["path"] == "fees.buy_fee_asset"
            and field["allowed_values"] == ["quote", "base"]
            for field in body["fields"]
        )
        preview = client.post(
            f"/api/studio/research/projects/{project['id']}/configuration/preview",
            json={"values": {"grid.regime.gates.persistence_bars": 7}},
        )
        assert preview.status_code == 200, preview.text
        reviewed = preview.json()
        assert reviewed["valid"] is True
        assert reviewed["effective"]["grid"]["adaptation_mode"] == "regime_aware"
        assert reviewed["effective"]["grid"]["regime"]["gates"]["persistence_bars"] == 7
        assert reviewed["warmup_bars"] > 0

        saved = client.post(
            f"/api/studio/research/projects/{project['id']}/configuration",
            json={
                "expected_revision": 1,
                "values": {"grid.regime.gates.persistence_bars": 7},
            },
        )
        assert saved.status_code == 201, saved.text
        saved_body = saved.json()
        config_id = saved_body["configuration"]["configuration_id"]
        assert saved_body["project"]["revision"] == 2
        assert saved_body["project"]["references"]["configuration"] == config_id
        fetched = client.get(
            f"/api/studio/research/projects/{project['id']}/configuration"
        )
        assert fetched.status_code == 200
        assert fetched.json()["configuration_id"] == config_id
        assert (
            client.get(
                f"/api/studio/research/projects/{project['id']}/configurations"
            ).json()[0]["configuration_id"]
            == config_id
        )
    finally:
        app.dependency_overrides.clear()


def test_configuration_cross_field_errors_and_inert_identity(tmp_path: Path) -> None:
    client = _client(tmp_path)
    try:
        project = client.post(
            "/api/studio/research/projects", json={"name": "Errors"}
        ).json()
        invalid = client.post(
            f"/api/studio/research/projects/{project['id']}/configuration/preview",
            json={
                "values": {
                    "grid.regime.indicators.fast_ema_period": 50,
                    "grid.regime.indicators.slow_ema_period": 20,
                }
            },
        )
        assert invalid.status_code == 200
        errors = invalid.json()["errors"]
        assert errors and any("fast_ema_period" in item["message"] for item in errors)
        first = client.post(
            f"/api/studio/research/projects/{project['id']}/configuration/preview",
            json={
                "values": {
                    "grid.regime.range_policy": "rolling",
                    "grid.regime.range_atr_multiplier": 9,
                }
            },
        ).json()
        second = client.post(
            f"/api/studio/research/projects/{project['id']}/configuration/preview",
            json={
                "values": {
                    "grid.regime.range_policy": "rolling",
                    "grid.regime.range_atr_multiplier": 99,
                }
            },
        ).json()
        assert first["configuration_identity"] == second["configuration_identity"]
        assert "grid.regime.range_atr_multiplier" in second["ignored_fields"]

        ordered = client.post(
            f"/api/studio/research/projects/{project['id']}/configuration/preview",
            json={
                "values": {
                    "grid.regime.action_policy.trend_down_allowed_actions": [
                        "hold",
                        "reduce_only_sell",
                    ]
                }
            },
        ).json()
        reordered = client.post(
            f"/api/studio/research/projects/{project['id']}/configuration/preview",
            json={
                "values": {
                    "grid.regime.action_policy.trend_down_allowed_actions": [
                        "reduce_only_sell",
                        "hold",
                        "hold",
                    ]
                }
            },
        ).json()
        assert ordered["configuration_identity"] == reordered["configuration_identity"]
        assert reordered["effective"]["grid"]["regime"]["action_policy"][
            "trend_down_allowed_actions"
        ] == ["hold", "reduce_only_sell"]
    finally:
        app.dependency_overrides.clear()


def test_configuration_edits_are_new_records_and_stale_writes_fail(
    tmp_path: Path,
) -> None:
    client = _client(tmp_path)
    try:
        project = client.post(
            "/api/studio/research/projects", json={"name": "History"}
        ).json()
        first = client.post(
            f"/api/studio/research/projects/{project['id']}/configuration",
            json={"expected_revision": 1, "values": {"grid.levels": 8}},
        )
        assert first.status_code == 201, first.text
        first_body = first.json()
        first_id = first_body["configuration"]["configuration_id"]
        second = client.post(
            f"/api/studio/research/projects/{project['id']}/configuration",
            json={"expected_revision": 2, "values": {"grid.levels": 9}},
        )
        assert second.status_code == 201, second.text
        second_body = second.json()
        assert second_body["configuration"]["configuration_id"] != first_id
        assert second_body["project"]["revision"] == 3
        history = client.get(
            f"/api/studio/research/projects/{project['id']}/configurations"
        ).json()
        assert {item["configuration_id"] for item in history} == {
            first_id,
            second_body["configuration"]["configuration_id"],
        }
        stale = client.post(
            f"/api/studio/research/projects/{project['id']}/configuration",
            json={"expected_revision": 2, "values": {"grid.levels": 11}},
        )
        assert stale.status_code == 409
        assert "stale project revision" in stale.json()["detail"]
        assert (
            client.get(
                f"/api/studio/research/projects/{project['id']}/configuration"
            ).json()["configuration_id"]
            == second_body["configuration"]["configuration_id"]
        )
    finally:
        app.dependency_overrides.clear()


def test_identical_values_are_owned_independently_by_each_project(
    tmp_path: Path,
) -> None:
    client = _client(tmp_path)
    try:
        first_project = client.post(
            "/api/studio/research/projects", json={"name": "First"}
        ).json()
        second_project = client.post(
            "/api/studio/research/projects", json={"name": "Second"}
        ).json()
        first = client.post(
            f"/api/studio/research/projects/{first_project['id']}/configuration",
            json={"expected_revision": 1, "values": {"grid.levels": 12}},
        )
        second = client.post(
            f"/api/studio/research/projects/{second_project['id']}/configuration",
            json={"expected_revision": 1, "values": {"grid.levels": 12}},
        )
        assert first.status_code == 201, first.text
        assert second.status_code == 201, second.text
        assert (
            first.json()["configuration"]["configuration_id"]
            != second.json()["configuration"]["configuration_id"]
        )
    finally:
        app.dependency_overrides.clear()


def test_review_binds_interval_warmup_range_and_data_identity() -> None:
    start = datetime(2024, 1, 1, tzinfo=timezone.utc)
    selection = SimpleNamespace(
        interval="1m",
        requested_start=start,
        requested_end=datetime(2024, 2, 1, tzinfo=timezone.utc),
        dataset_identity="a" * 64,
        range_identity="b" * 64,
        symbol="BTCEUR",
    )
    request = ResearchConfigurationPreviewRequest(values={})
    first = build_review(request, project_id="project-1", selection=selection)
    changed_data = build_review(
        request,
        project_id="project-1",
        selection=SimpleNamespace(**{**selection.__dict__, "range_identity": "c" * 64}),
    )

    assert first.valid is True
    assert first.dataset_interval == "1m"
    assert first.bound_dataset_identity == "a" * 64
    assert first.bound_range_identity == "b" * 64
    assert first.effective["exchange_rules"]["enabled"] is True
    assert {
        "data",
        "filter",
        "margin",
        "market_type",
        "n_trials",
        "symbol",
    }.isdisjoint(first.effective)
    assert first.warmup_duration_seconds == first.warmup_bars * 60
    assert first.estimated_eligible_replay_start == start + timedelta(
        minutes=first.warmup_bars
    )
    assert first.configuration_identity != changed_data.configuration_identity


def test_spot_catalogue_and_backend_owned_input_safety(tmp_path: Path) -> None:
    client = _client(tmp_path)
    try:
        project = client.post(
            "/api/studio/research/projects", json={"name": "Spot"}
        ).json()
        catalogue = client.get(
            f"/api/studio/research/projects/{project['id']}/configuration/catalogue"
        ).json()
        direction = next(
            field for field in catalogue["fields"] if field["path"] == "grid.direction"
        )
        bootstrap = next(
            field for field in catalogue["fields"] if field["path"] == "bootstrap.side"
        )
        participation = next(
            field
            for field in catalogue["fields"]
            if field["path"] == "fill.participation"
        )
        take_profit = next(
            field
            for field in catalogue["fields"]
            if field["path"] == "grid.take_profit_frac"
        )
        allocation = next(
            field for field in catalogue["fields"] if field["path"] == "initial_cash"
        )
        assert direction["allowed_values"] == ["neutral", "long"]
        assert direction["default_value"] == "neutral"
        assert bootstrap["fixed"] is True
        assert bootstrap["allowed_values"] == ["LONG"]
        assert "more bar volume" in participation["increase_consequence"]
        assert "Constrains" in participation["decrease_consequence"]
        assert take_profit["name"] == "Global take-profit fraction"
        assert "reduce-only exit for all base holdings" in take_profit["purpose"]
        assert "above the grid upper bound" in take_profit["purpose"]
        assert "farther above the grid upper bound" in take_profit["increase_consequence"]
        assert "closer to the grid upper bound" in take_profit["decrease_consequence"]
        assert allocation["default_value"] == 250.0
        assert allocation["fixed"] is True

        unsafe = client.post(
            f"/api/studio/research/projects/{project['id']}/configuration/preview",
            json={
                "values": {
                    "grid.direction": "short",
                    "bootstrap.side": "SHORT",
                    "symbol": "BTCEUR",
                    "margin": {"leverage": 1},
                    "data": {"kind": "binance"},
                    "exchange_rules": {"enabled": True},
                    "grid.unknown_control": 42,
                }
            },
        )
        assert unsafe.status_code == 200
        errors = unsafe.json()["errors"]
        fields = {item["field"] for item in errors}
        assert {
            "grid.direction",
            "bootstrap.side",
            "symbol",
            "margin",
            "data",
            "exchange_rules",
            "grid.unknown_control",
        } <= fields
    finally:
        app.dependency_overrides.clear()
