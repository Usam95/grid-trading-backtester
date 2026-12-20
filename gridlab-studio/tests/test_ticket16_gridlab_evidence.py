from __future__ import annotations

import time
from datetime import datetime, timedelta
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from backend.app import app
from backend.gridlab_runs import (
    _run_engine,
    _load_snapshot,
    build_gridlab_studio_configuration,
    compute_gridlab_run_evidence,
    resolve_gridlab_dataset_selection,
)
from backend.schemas import GridLabRunEvidence, GridLabRunRequest, GridLabRunSubmissionSpec
from backend.studio_analysis import DatasetAnalysisService
from gridlab.config.models import GridConfig
from gridlab.data.binance_panel import read_synchronized_production_archive
from archive_test_support import PRODUCTION_ARCHIVE as ARCHIVE


@pytest.fixture(autouse=True)
def _bind_test_archive(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("GRIDLAB_STUDIO_PRODUCTION_ARCHIVE", str(ARCHIVE))


def _client(tmp_path: Path) -> TestClient:
    return TestClient(app)


def _request(selection) -> GridLabRunRequest:
    return GridLabRunRequest(
        dataset_identity=selection.dataset_identity,
        range_identity=selection.range_identity,
        strict_replay=True,
        spec=GridLabRunSubmissionSpec(
            grid={
                "adaptation_mode": "regime_aware",
                "regime": {
                    "schema_version": "regime-adaptation-config/v2",
                    "range_policy": "rolling",
                    "range_lookback_bars": 100,
                    "range_atr_multiplier": 2.0,
                    "spacing_atr_multiplier": 1.5,
                    "indicators": {
                        "schema_version": "regime-indicators/v2",
                        "fast_ema_period": 40,
                        "slow_ema_period": 80,
                        "ema_slope_lookback": 8,
                        "rsi_period": 14,
                        "rsi_trend_up_threshold": 60.0,
                        "rsi_trend_down_threshold": 40.0,
                        "adx_period": 14,
                        "adx_trend_enter_threshold": 25.0,
                        "adx_trend_exit_threshold": 20.0,
                        "atr_period": 14,
                        "volatility_window": 96,
                        "high_volatility_enter_percentile": 0.8,
                        "high_volatility_exit_percentile": 0.65,
                        "high_volatility_atr_pct_threshold": 0.01,
                    },
                    "gates": {
                        "schema_version": "regime-gates/v3",
                        "persistence_bars": 3,
                        "minimum_epoch_age_bars": 2,
                        "cooldown_bars": 1,
                        "minimum_center_shift_atr": 0.2,
                        "minimum_range_width_change_fraction": 0.2,
                    },
                    "action_policy": {
                        "schema_version": "regime-action-policy/v1",
                        "range_normal_allowed_actions": [
                            "hold",
                            "exposure_increasing_buy",
                        ],
                        "range_high_volatility_allowed_actions": ["hold"],
                        "trend_up_allowed_actions": [
                            "hold",
                            "exposure_increasing_buy",
                            "reduce_only_sell",
                        ],
                        "trend_down_allowed_actions": ["hold", "reduce_only_sell"],
                        "uncertain_allowed_actions": ["hold"],
                    },
                },
            }
        ),
    )


def _select(
    browser: dict[str, object],
    panel: dict[str, object],
    symbol: str,
    start: datetime,
    end: datetime,
):
    return resolve_gridlab_dataset_selection(
        browser,
        panel,
        symbol,
        start,
        end,
        strict_replay=True,
    )


def _select_minutes(
    browser: dict[str, object],
    panel: dict[str, object],
    symbol: str,
    minutes: int,
):
    dataset = next(item for item in browser["datasets"] if item["symbol"] == symbol)
    verified = dataset["verified_ranges"][0]
    start = datetime.fromisoformat(verified["start"])
    return _select(browser, panel, symbol, start, start + timedelta(minutes=minutes))


def _run_route(client: TestClient, request: GridLabRunRequest) -> dict[str, object]:
    created = client.post(
        "/api/studio/gridlab/runs",
        json=request.model_dump(mode="json"),
    )
    assert created.status_code == 202, created.text
    job = created.json()

    for _ in range(240):
        current = client.get(f"/api/studio/gridlab/runs/{job['id']}")
        assert current.status_code == 200, current.text
        record = current.json()
        if record["status"] == "COMPLETED":
            return record
        time.sleep(0.05)

    pytest.fail("Grid Lab run did not complete in time")


def test_gridlab_run_evidence_schema_contract_validation(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("GRIDLAB_STUDIO_DATABASE", str(tmp_path / "studio.sqlite3"))
    root = ARCHIVE
    browser = DatasetAnalysisService(root).datasets()
    panel = read_synchronized_production_archive(root)
    dataset = next(item for item in browser["datasets"] if item["symbol"] == "DOGEEUR")
    verified = dataset["verified_ranges"][0]
    selection = _select(
        browser,
        panel,
        "DOGEEUR",
        datetime.fromisoformat(verified["start"]),
        datetime.fromisoformat(verified["end"]),
    )

    artifact = compute_gridlab_run_evidence(
        _request(selection), browser, panel, root
    )

    validated = GridLabRunEvidence.model_validate(artifact.model_dump(mode="json"))
    assert validated.provenance.computed is True
    assert validated.transition_evidence is not None
    assert len(validated.epochs) == len(artifact.epochs)


def test_gridlab_run_engine_exposes_real_indicator_snapshots(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("GRIDLAB_STUDIO_DATABASE", str(tmp_path / "studio.sqlite3"))
    root = ARCHIVE
    browser = DatasetAnalysisService(root).datasets()
    panel = read_synchronized_production_archive(root)
    dataset = next(item for item in browser["datasets"] if item["symbol"] == "DOGEEUR")
    verified = dataset["verified_ranges"][0]
    selection = _select(
        browser,
        panel,
        "DOGEEUR",
        datetime.fromisoformat(verified["start"]),
        datetime.fromisoformat(verified["end"]),
    )

    artifact = compute_gridlab_run_evidence(_request(selection), browser, panel, root)

    assert len(artifact.engine.indicator_snapshots) == artifact.engine.bars
    assert artifact.engine.indicator_snapshots[0].bar_index == 0
    assert artifact.engine.indicator_snapshots[-1].bar_index == artifact.engine.bars - 1
    assert any(snapshot.fast_ema is not None for snapshot in artifact.engine.indicator_snapshots)
    assert any(snapshot.rsi is not None for snapshot in artifact.engine.indicator_snapshots)
    assert any(snapshot.adx is not None for snapshot in artifact.engine.indicator_snapshots)


def test_gridlab_run_provenance_marks_missing_transition_sections(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("GRIDLAB_STUDIO_DATABASE", str(tmp_path / "studio.sqlite3"))
    root = ARCHIVE
    browser = DatasetAnalysisService(root).datasets()
    panel = read_synchronized_production_archive(root)
    dataset = next(item for item in browser["datasets"] if item["symbol"] == "DOGEEUR")
    verified = dataset["verified_ranges"][0]
    short_start = datetime.fromisoformat(verified["start"])
    short_end = short_start + timedelta(minutes=60)
    selection = _select(browser, panel, "DOGEEUR", short_start, short_end)

    artifact = _run_engine(
        _request(selection),
        selection,
        root,
        build_gridlab_studio_configuration(),
    )

    assert artifact.provenance.computed is False
    assert artifact.provenance.unverified_sections == ["transition_evidence", "transition_posture_evidence"]
    assert artifact.transition_evidence is None
    assert artifact.epochs == []

    full_selection = _select(
        browser,
        panel,
        "DOGEEUR",
        datetime.fromisoformat(verified["start"]),
        datetime.fromisoformat(verified["end"]),
    )
    computed = _run_engine(
        _request(full_selection),
        full_selection,
        root,
        build_gridlab_studio_configuration(),
    )

    assert computed.provenance.computed is True
    assert computed.provenance.unverified_sections == ["paired_cycles"]
    assert computed.paired_cycles is not None
    assert computed.paired_cycles.status == "unavailable"
    assert computed.paired_cycles.unavailable_reason in {
        "unbound_paired_order_obligation",
        "ticket08_projection_rejected_engine_evidence: epoch rung already has an effective managed order",
    }
    assert "paired_cycles" not in computed.provenance.required_sections
    assert computed.transition_evidence is not None
    assert any(epoch.status == "activated" for epoch in computed.epochs)


def test_gridlab_run_provenance_treats_zero_transitions_as_computed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("GRIDLAB_STUDIO_DATABASE", str(tmp_path / "studio.sqlite3"))
    root = ARCHIVE
    browser = DatasetAnalysisService(root).datasets()
    panel = read_synchronized_production_archive(root)

    selection = _select_minutes(browser, panel, "DOGEEUR", 100)
    artifact = _run_engine(
        _request(selection),
        selection,
        root,
        build_gridlab_studio_configuration(),
    )

    assert artifact.provenance.computed is True
    assert artifact.provenance.unverified_sections == []
    assert artifact.transition_evidence == []
    assert artifact.epochs and all(epoch.status is None for epoch in artifact.epochs)


def _preview(client: TestClient, request: GridLabRunRequest) -> dict[str, object]:
    response = client.post(
        "/api/studio/gridlab/runs/preview",
        json=request.model_dump(mode="json"),
    )
    assert response.status_code == 200, response.text
    return response.json()


def _preview_selection():
    root = ARCHIVE
    browser = DatasetAnalysisService(root).datasets()
    panel = read_synchronized_production_archive(root)
    dataset = next(item for item in browser["datasets"] if item["symbol"] == "DOGEEUR")
    verified = dataset["verified_ranges"][0]
    selection = _select(
        browser,
        panel,
        "DOGEEUR",
        datetime.fromisoformat(verified["start"]),
        datetime.fromisoformat(verified["end"]),
    )
    return selection


def test_gridlab_run_uses_regime_lookback_in_effective_config_and_strategy(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("GRIDLAB_STUDIO_DATABASE", str(tmp_path / "studio.sqlite3"))
    root = ARCHIVE
    browser = DatasetAnalysisService(root).datasets()
    panel = read_synchronized_production_archive(root)
    dataset = next(item for item in browser["datasets"] if item["symbol"] == "DOGEEUR")
    verified = dataset["verified_ranges"][0]
    selection = _select(
        browser,
        panel,
        "DOGEEUR",
        datetime.fromisoformat(verified["start"]),
        datetime.fromisoformat(verified["end"]),
    )

    request = _request(selection)
    request.spec.grid.regime.range_lookback_bars = 37

    configuration = build_gridlab_studio_configuration()
    artifact = _run_engine(request, selection, root, configuration)
    effective = artifact.submitted_configuration.effective

    assert effective["grid"]["regime"]["range_lookback_bars"] == 37

    from gridlab.api.facade import BacktestSpec, _build_strategy

    _, data = _load_snapshot(selection, root)

    run_spec = BacktestSpec.from_dict(
        {
            **effective,
            "data": {
                "kind": "dataframe",
                "records": [
                    {
                        "timestamp": candle.timestamp.isoformat(),
                        "open": candle.open,
                        "high": candle.high,
                        "low": candle.low,
                        "close": candle.close,
                        "volume": candle.volume,
                    }
                    for candle in data.as_list()
                ],
            },
        }
    )
    # The replay engine builds the same GridStrategy from the same effective
    # config surface; the range policy must use the submitted regime lookback.
    strategy = _build_strategy(run_spec)
    assert getattr(strategy.range_policy, "lookback", None) == 37


def test_gridlab_run_provenance_treats_blocked_transitions_as_computed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("GRIDLAB_STUDIO_DATABASE", str(tmp_path / "studio.sqlite3"))
    root = ARCHIVE
    browser = DatasetAnalysisService(root).datasets()
    panel = read_synchronized_production_archive(root)

    selection = _select_minutes(browser, panel, "DOGEEUR", 120)
    artifact = _run_engine(
        _request(selection),
        selection,
        root,
        build_gridlab_studio_configuration(),
    )

    assert artifact.provenance.computed is True
    assert artifact.provenance.unverified_sections == []
    assert artifact.transition_evidence is not None
    assert artifact.posture_evidence is not None
    assert artifact.posture_evidence.blocked_postures
    assert not any(epoch.status == "activated" for epoch in artifact.epochs)


def test_gridlab_run_route_executes_real_backtest(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("GRIDLAB_STUDIO_DATABASE", str(tmp_path / "studio.sqlite3"))
    root = ARCHIVE
    browser = DatasetAnalysisService(root).datasets()
    panel = read_synchronized_production_archive(root)
    dataset = next(item for item in browser["datasets"] if item["symbol"] == "DOGEEUR")
    verified = dataset["verified_ranges"][0]
    selection = _select(
        browser,
        panel,
        "DOGEEUR",
        datetime.fromisoformat(verified["start"]),
        datetime.fromisoformat(verified["end"]),
    )
    request = _request(selection)
    expected = compute_gridlab_run_evidence(request, browser, panel, root)

    with _client(tmp_path) as client:
        record = _run_route(client, request)

    route_evidence = GridLabRunEvidence.model_validate(record["result"])
    assert route_evidence.provenance.computed is True
    assert route_evidence.model_dump(mode="json")["epochs"] == expected.model_dump(mode="json")["epochs"]
    assert route_evidence.engine.metrics == expected.engine.metrics
    assert route_evidence.submitted_configuration.effective == expected.submitted_configuration.effective


def test_gridlab_run_preview_route_returns_backend_owned_effective_configuration(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The review/preview route must merge submitted overrides with backend
    defaults using the same path execution uses, and must not diverge from
    the effective configuration the run route later reports."""
    monkeypatch.setenv("GRIDLAB_STUDIO_DATABASE", str(tmp_path / "studio.sqlite3"))
    root = ARCHIVE
    browser = DatasetAnalysisService(root).datasets()
    panel = read_synchronized_production_archive(root)
    dataset = next(item for item in browser["datasets"] if item["symbol"] == "DOGEEUR")
    verified = dataset["verified_ranges"][0]
    selection = _select(
        browser,
        panel,
        "DOGEEUR",
        datetime.fromisoformat(verified["start"]),
        datetime.fromisoformat(verified["end"]),
    )
    # Submit only an override for spacing_atr_multiplier; everything else must
    # be filled in from backend defaults (inherited, not invented by the
    # browser).
    request = GridLabRunRequest(
        dataset_identity=selection.dataset_identity,
        range_identity=selection.range_identity,
        strict_replay=True,
        spec=GridLabRunSubmissionSpec(
            grid={
                "adaptation_mode": "regime_aware",
                "regime": {"spacing_atr_multiplier": 9.5},
            }
        ),
    )

    with _client(tmp_path) as client:
        preview_response = client.post(
            "/api/studio/gridlab/runs/preview",
            json=request.model_dump(mode="json"),
        )
        assert preview_response.status_code == 200, preview_response.text
        preview = preview_response.json()

        # Submitted override is preserved verbatim.
        assert preview["submitted"]["spec"]["grid"]["regime"]["spacing_atr_multiplier"] == 9.5
        # Inherited default fields are present in the effective configuration
        # even though the browser never submitted them.
        effective_regime = preview["effective"]["grid"]["regime"]
        assert effective_regime["spacing_atr_multiplier"] == 9.5
        assert effective_regime["range_policy"] in ("rolling", "atr")
        assert "indicators" in effective_regime
        assert effective_regime["indicators"]["fast_ema_period"] > 0

        record = _run_route(client, request)

    # Preview and execution must not diverge: same effective configuration
    # and same effective identity bind preview, job, and result together.
    assert record["result"]["submitted_configuration"]["effective"] == preview["effective"]
    assert (
        record["result"]["submitted_configuration"]["effective_identity"]
        == preview["effective_identity"]
    )
    assert record["identity"]["configuration"] == preview["effective_identity"]


def test_gridlab_run_preview_route_default_only_request_uses_all_backend_defaults(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A request with no regime overrides must still resolve a complete
    effective configuration purely from backend defaults."""
    monkeypatch.setenv("GRIDLAB_STUDIO_DATABASE", str(tmp_path / "studio.sqlite3"))
    root = ARCHIVE
    browser = DatasetAnalysisService(root).datasets()
    panel = read_synchronized_production_archive(root)
    dataset = next(item for item in browser["datasets"] if item["symbol"] == "DOGEEUR")
    verified = dataset["verified_ranges"][0]
    selection = _select(
        browser,
        panel,
        "DOGEEUR",
        datetime.fromisoformat(verified["start"]),
        datetime.fromisoformat(verified["end"]),
    )
    request = GridLabRunRequest(
        dataset_identity=selection.dataset_identity,
        range_identity=selection.range_identity,
        strict_replay=True,
        spec=GridLabRunSubmissionSpec(grid={"adaptation_mode": "fixed"}),
    )

    with _client(tmp_path) as client:
        response = client.post(
            "/api/studio/gridlab/runs/preview",
            json=request.model_dump(mode="json"),
        )
        assert response.status_code == 200, response.text
        preview = response.json()

    assert preview["submitted"]["spec"]["grid"] == {"adaptation_mode": "fixed"}
    assert preview["effective"]["grid"]["adaptation_mode"] == "fixed"
    # Fixed mode should not fabricate a regime block.
    assert "regime" not in preview["effective"]["grid"] or preview["effective"]["grid"].get("regime") is None
    assert preview["submitted_identity"].startswith("gridlab-submitted/v1:")
    assert preview["effective_identity"].startswith("gridlab-effective/v1:")
    # A different adaptation mode with otherwise-identical inputs must
    # produce a materially different effective identity (distinctness of
    # Fixed vs Legacy vs Regime aware, not a shape-only contract).
    legacy_request = GridLabRunRequest(
        dataset_identity=selection.dataset_identity,
        range_identity=selection.range_identity,
        strict_replay=True,
        spec=GridLabRunSubmissionSpec(grid={"adaptation_mode": "legacy_price_drift"}),
    )
    with _client(tmp_path) as client:
        legacy_response = client.post(
            "/api/studio/gridlab/runs/preview",
            json=legacy_request.model_dump(mode="json"),
        )
        assert legacy_response.status_code == 200, legacy_response.text
        legacy_preview = legacy_response.json()

    assert legacy_preview["effective_identity"] != preview["effective_identity"]
    assert legacy_preview["effective"]["grid"]["adaptation_mode"] == "legacy_price_drift"


@pytest.mark.parametrize(
    ("range_policy", "active_fields", "ignored_fields", "active_summary", "ignored_summary"),
    [
        (
            "rolling",
            ["grid.regime.range_lookback_bars"],
            ["grid.regime.range_atr_multiplier"],
            "range_lookback_bars = 100",
            "range_atr_multiplier (inactive for this range policy)",
        ),
        (
            "atr",
            ["grid.regime.range_atr_multiplier"],
            ["grid.regime.range_lookback_bars"],
            "range_atr_multiplier = 2.0",
            "range_lookback_bars (inactive for this range policy)",
        ),
    ],
)
def test_gridlab_run_preview_reports_range_policy_field_activity_and_summary(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    range_policy: str,
    active_fields: list[str],
    ignored_fields: list[str],
    active_summary: str,
    ignored_summary: str,
) -> None:
    monkeypatch.setenv("GRIDLAB_STUDIO_DATABASE", str(tmp_path / "studio.sqlite3"))
    selection = _preview_selection()
    request = _request(selection)
    request.spec.grid.regime.range_policy = range_policy

    with _client(tmp_path) as client:
        preview = _preview(client, request)

    assert preview["active_fields"] == active_fields
    assert preview["ignored_fields"] == ignored_fields
    summary = preview["summary"]
    expected_keys = {
        "adaptation_mode",
        "dataset_identity",
        "range_identity",
        "strict_replay",
        "initial_quote_allocation",
        "base_holdings_bootstrap_allocation",
        "direction",
        "spacing",
        "grid_levels",
        "sizing_mode",
        "sizing_value",
        "maker_fee",
        "taker_fee",
        "fill_mode",
        "take_profit_fraction",
        "stop_loss_fraction",
        "max_base_inventory",
        "range_policy",
        "active_range_parameter",
        "ignored_range_parameter",
        "spacing_atr_multiplier",
        "classifier_fingerprint",
        "action_policy_fingerprint",
    }
    assert expected_keys.issubset(summary)
    assert all(isinstance(value, str) for value in summary.values())
    assert summary["range_policy"] == range_policy
    assert summary["active_range_parameter"] == active_summary
    assert summary["ignored_range_parameter"] == ignored_summary


def test_gridlab_run_preview_ignored_range_field_does_not_change_effective_identity(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("GRIDLAB_STUDIO_DATABASE", str(tmp_path / "studio.sqlite3"))
    selection = _preview_selection()
    first_request = _request(selection)
    second_request = _request(selection)
    second_request.spec.grid.regime.range_atr_multiplier = 99.0

    with _client(tmp_path) as client:
        first_preview = _preview(client, first_request)
        second_preview = _preview(client, second_request)

    assert first_preview["effective_identity"] == second_preview["effective_identity"]
    assert first_preview["submitted"]["spec"]["grid"]["regime"]["range_atr_multiplier"] == 2.0
    assert second_preview["submitted"]["spec"]["grid"]["regime"]["range_atr_multiplier"] == 99.0


def test_gridlab_run_preview_active_range_field_changes_effective_identity(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("GRIDLAB_STUDIO_DATABASE", str(tmp_path / "studio.sqlite3"))
    selection = _preview_selection()
    first_request = _request(selection)
    second_request = _request(selection)
    second_request.spec.grid.regime.range_lookback_bars = 101

    with _client(tmp_path) as client:
        first_preview = _preview(client, first_request)
        second_preview = _preview(client, second_request)

    assert first_preview["effective_identity"] != second_preview["effective_identity"]
    assert first_preview["effective"]["grid"]["regime"]["range_lookback_bars"] == 100
    assert second_preview["effective"]["grid"]["regime"]["range_lookback_bars"] == 101


def test_gridlab_run_preview_missing_ignored_range_field_uses_stable_effective_identity(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("GRIDLAB_STUDIO_DATABASE", str(tmp_path / "studio.sqlite3"))
    selection = _preview_selection()
    complete_request = _request(selection)
    incomplete_request = _request(selection)
    incomplete_payload = incomplete_request.model_dump(mode="json")
    incomplete_payload["spec"]["grid"]["regime"].pop("range_atr_multiplier")

    with _client(tmp_path) as client:
        complete_preview = _preview(client, complete_request)
        incomplete_response = client.post(
            "/api/studio/gridlab/runs/preview",
            json=incomplete_payload,
        )
        assert incomplete_response.status_code == 200, incomplete_response.text
        incomplete_preview = incomplete_response.json()

    assert incomplete_preview["effective_identity"] == complete_preview["effective_identity"]
    assert incomplete_preview["effective"]["grid"]["regime"]["range_atr_multiplier"] == 2.0


def test_gridlab_run_evidence_does_not_emit_spacing_warning_for_default_regime_spacing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("GRIDLAB_STUDIO_DATABASE", str(tmp_path / "studio.sqlite3"))
    root = ARCHIVE
    browser = DatasetAnalysisService(root).datasets()
    panel = read_synchronized_production_archive(root)
    dataset = next(item for item in browser["datasets"] if item["symbol"] == "DOGEEUR")
    verified = dataset["verified_ranges"][0]
    selection = _select(
        browser,
        panel,
        "DOGEEUR",
        datetime.fromisoformat(verified["start"]),
        datetime.fromisoformat(verified["end"]),
    )

    with _client(tmp_path) as client:
        record = _run_route(client, _request(selection))

    warnings = record["result"]["warnings"]
    assert not any(
        warning.startswith("tight_spacing_economic_risk:")
        or warning.startswith("thin_spacing_margin:")
        for warning in warnings
    )


def test_gridlab_run_evidence_warns_when_round_trip_fees_exceed_regime_spacing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("GRIDLAB_STUDIO_DATABASE", str(tmp_path / "studio.sqlite3"))
    root = ARCHIVE
    browser = DatasetAnalysisService(root).datasets()
    panel = read_synchronized_production_archive(root)
    dataset = next(item for item in browser["datasets"] if item["symbol"] == "DOGEEUR")
    verified = dataset["verified_ranges"][0]
    start = datetime.fromisoformat(verified["start"])
    end = datetime.fromisoformat(verified["end"])
    selection = _select(
        browser,
        panel,
        "DOGEEUR",
        start,
        end,
    )

    # Keep maker fees fixed so the replay activates real epochs, then compare
    # their rung spacing with the advisory round-trip taker threshold.
    request = _request(selection)
    request.start = start
    request.end = end
    request.spec = GridLabRunSubmissionSpec.model_validate({
        **request.spec.model_dump(exclude_none=True),
        "grid": {**request.spec.grid.model_dump(exclude_none=True), "levels": 24},
        "fees": {"maker": 0.001, "taker": 0.015},
    })

    with _client(tmp_path) as client:
        record = _run_route(client, request)

    result = record["result"]
    active_epochs = [
        epoch
        for epoch in result["epochs"]
        if epoch.get("active") or epoch.get("status") == "activated"
    ]
    expected_warnings = []
    for epoch in active_epochs:
        lower = epoch["lower"]
        upper = epoch["upper"]
        levels = epoch["levels"]
        if lower is None or upper is None or levels is None:
            continue
        rung_width = (upper - lower) / max(levels - 1, 1)
        reference_price = (upper + lower) / 2
        rung_fraction = rung_width / reference_price
        round_trip_fee_fraction = 2 * result["submitted_configuration"]["effective"]["fees"]["taker"]
        if rung_fraction < round_trip_fee_fraction:
            expected_warnings.append(
                f"tight_spacing_economic_risk:epoch={epoch['epoch_index']}:"
                f"rung_fraction={rung_fraction:.6f}:"
                f"round_trip_fee_fraction={round_trip_fee_fraction:.6f}"
            )
        elif round_trip_fee_fraction <= rung_fraction < round_trip_fee_fraction * 1.5:
            expected_warnings.append(
                f"thin_spacing_margin:epoch={epoch['epoch_index']}:"
                f"rung_fraction={rung_fraction:.6f}:"
                f"round_trip_fee_fraction={round_trip_fee_fraction:.6f}"
            )

    assert any(warning.startswith("tight_spacing_economic_risk:") for warning in result["warnings"]), {
        "actual": result["warnings"],
        "expected": expected_warnings,
        "active_epochs": len(active_epochs),
        "epoch_sample": [
            (epoch["lower"], epoch["upper"], epoch["levels"])
            for epoch in active_epochs[:3]
        ],
        "fees": result["submitted_configuration"]["effective"]["fees"],
    }
    actual_spacing_warnings = {
        warning for warning in result["warnings"]
        if warning.startswith(("tight_spacing_economic_risk:", "thin_spacing_margin:"))
    }
    assert actual_spacing_warnings == set(expected_warnings)


def test_gridlab_effective_configuration_matches_ticket11_resolution(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("GRIDLAB_STUDIO_DATABASE", str(tmp_path / "studio.sqlite3"))
    root = ARCHIVE
    browser = DatasetAnalysisService(root).datasets()
    panel = read_synchronized_production_archive(root)
    dataset = next(item for item in browser["datasets"] if item["symbol"] == "DOGEEUR")
    verified = dataset["verified_ranges"][0]
    selection = _select(
        browser,
        panel,
        "DOGEEUR",
        datetime.fromisoformat(verified["start"]),
        datetime.fromisoformat(verified["end"]),
    )
    request = _request(selection)
    artifact = compute_gridlab_run_evidence(request, browser, panel, root)

    defaults = build_gridlab_studio_configuration().default_spec.model_dump(exclude_none=True)
    effective = {
        **defaults,
        "symbol": selection.dataset.symbol,
        "base_asset": "DOGE",
        "quote_asset": "EUR",
        "grid": {**defaults.get("grid", {}), **request.spec.grid.model_dump(exclude_none=True)},
    }
    effective.pop("data", None)

    assert artifact.submitted_configuration.effective == effective
    assert GridConfig(**artifact.submitted_configuration.effective["grid"]).fingerprint == GridConfig(**effective["grid"]).fingerprint
