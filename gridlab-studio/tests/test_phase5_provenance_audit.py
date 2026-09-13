from __future__ import annotations

from copy import deepcopy
from datetime import datetime, timedelta
from pathlib import Path

import pytest
from pydantic import ValidationError

from backend.gridlab_runs import (
    _run_engine,
    build_gridlab_studio_configuration,
    compute_gridlab_run_evidence,
    resolve_gridlab_dataset_selection,
)
from backend.schemas import (
    GridLabEpochEvidence,
    GridLabRunEvidence,
    GridLabRunRequest,
    GridLabRunSubmissionSpec,
)
from backend.studio_analysis import DatasetAnalysisService
from gridlab.data.binance_panel import read_synchronized_production_archive


ARCHIVE = Path(__file__).resolve().parents[1] / ".studio" / "production-archive"


def _selection(symbol: str = "DOGEEUR"):
    browser = DatasetAnalysisService(ARCHIVE).datasets()
    panel = read_synchronized_production_archive(ARCHIVE)
    dataset = next(item for item in browser["datasets"] if item["symbol"] == symbol)
    verified = dataset["verified_ranges"][0]
    start = datetime.fromisoformat(verified["start"])
    end = datetime.fromisoformat(verified["end"])
    selection = resolve_gridlab_dataset_selection(
        browser, panel, symbol, start, end, strict_replay=True
    )
    return browser, panel, selection


def _request(selection, lookback_bars: int) -> GridLabRunRequest:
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
                    "range_lookback_bars": lookback_bars,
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
                        "trend_down_allowed_actions": [
                            "hold",
                            "reduce_only_sell",
                        ],
                        "uncertain_allowed_actions": ["hold"],
                    },
                },
            }
        ),
    )


def _full_artifact(lookback_bars: int):
    browser, panel, selection = _selection()
    return compute_gridlab_run_evidence(
        _request(selection, lookback_bars),
        browser,
        panel,
        ARCHIVE,
        build_gridlab_studio_configuration(),
    )


def test_real_evidence_changes_with_real_inputs() -> None:
    artifact_blocked = _full_artifact(37)
    artifact_activated = _full_artifact(100)

    blocked_intervals = artifact_blocked.posture_evidence.blocked_postures
    blocked_epoch = next(
        record
        for interval in blocked_intervals
        for record in [
            interval.entry_record,
            *(change.record for change in interval.material_reason_changes),
        ]
        if record.raw_state == "TREND_DOWN"
    )
    activated_epoch = next(
        epoch for epoch in artifact_activated.transition_evidence or [] if epoch.status == "activated"
    )

    assert blocked_epoch.status == "blocked"
    assert blocked_epoch.decision_outcome == "BLOCK_EXPOSURE"
    assert any(not gate.passed for gate in blocked_epoch.gates)

    assert activated_epoch.status == "activated"
    assert activated_epoch.decision_outcome == "REQUEST_TRANSITION"
    assert activated_epoch.activated_epoch_index == 72
    assert all(gate.passed for gate in activated_epoch.gates)

    assert blocked_epoch.gates[0].observed["raw_state"] == "TREND_DOWN"
    assert activated_epoch.gates[0].observed["raw_state"] == "RANGE_NORMAL"


def test_missing_transition_sections_are_explicitly_marked_unverified() -> None:
    browser, panel, selection = _selection()
    short_start = selection.selected_range.start
    short_selection = resolve_gridlab_dataset_selection(
        browser,
        panel,
        selection.dataset.symbol,
        short_start,
        short_start + timedelta(minutes=60),
        strict_replay=True,
    )

    artifact = _run_engine(
        _request(short_selection, 100),
        short_selection,
        ARCHIVE,
        build_gridlab_studio_configuration(),
    )

    assert artifact.provenance.computed is False
    assert artifact.provenance.unverified_sections == ["transition_evidence", "transition_posture_evidence"]
    assert artifact.transition_evidence is None
    assert artifact.epochs == []


def test_schema_contract_rejects_or_coerces_nested_evidence_fields() -> None:
    artifact = _full_artifact(100)

    snapshot_payload = artifact.engine.indicator_snapshots[0].model_dump(mode="json")
    snapshot_payload["rsi"] = "57.22"
    validated_snapshot = artifact.engine.indicator_snapshots[0].model_validate(
        snapshot_payload
    )
    assert validated_snapshot.rsi == pytest.approx(57.22)

    bad_snapshot_payload = deepcopy(snapshot_payload)
    bad_snapshot_payload["rsi"] = "not-a-number"
    with pytest.raises(ValidationError):
        type(validated_snapshot).model_validate(bad_snapshot_payload)

    bad_epoch_payload = next(
        epoch for epoch in artifact.transition_evidence or [] if epoch.status == "activated"
    ).model_dump(mode="json")
    bad_epoch_payload["decision_outcome"] = "NOT_REAL"
    with pytest.raises(ValidationError):
        GridLabEpochEvidence.model_validate(bad_epoch_payload)

    payload = artifact.model_dump(mode="json")
    payload["engine"]["indicator_snapshots"]["chunks"][0]["columns"]["rsi"][0] = "not-a-number"
    with pytest.raises(ValidationError):
        GridLabRunEvidence.model_validate(payload)
