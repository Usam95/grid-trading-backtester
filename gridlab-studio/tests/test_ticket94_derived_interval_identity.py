"""Ticket 94: derived market intervals retain their own immutable identity."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest

from backend.research_cache import preprocessing_identity, trial_cache_identity
from gridlab.core.models import Candle
from gridlab.data.derived_interval import (
    classify_interval_evidence,
    derived_interval_identity,
    resample_ohlcv_candles,
)


def _source_candles() -> list[Candle]:
    start = datetime(2025, 7, 29, tzinfo=timezone.utc)
    return [
        Candle(
            timestamp=start + timedelta(minutes=index),
            open=2.0 + index / 100,
            high=2.1 + index / 100,
            low=1.9 + index / 100,
            close=2.05 + index / 100,
            volume=10 + index,
            index=index,
        )
        for index in range(10)
    ]


def _identity(candles: list[Candle], *, target_interval: str):
    start = datetime(2025, 7, 29, tzinfo=timezone.utc)
    return derived_interval_identity(
        source_dataset_identity="source-dataset-identity",
        source_range_identity="source-range-identity",
        source_interval="1m",
        target_interval=target_interval,
        algorithm="ohlcv_utc_bucket_aggregation",
        algorithm_version="v1",
        aggregation_boundary="utc_epoch_aligned",
        aggregation_timezone="UTC",
        requested_start=start,
        requested_end=start + timedelta(minutes=10),
        candles=candles,
    )


def test_native_and_derived_intervals_have_stable_distinct_identities():
    source = _source_candles()
    start = source[0].timestamp
    end = start + timedelta(minutes=10)
    one_minute = resample_ohlcv_candles(
        source,
        source_interval="1m",
        target_interval="1m",
        requested_start=start,
        requested_end=end,
    )
    five_minute = resample_ohlcv_candles(
        source,
        source_interval="1m",
        target_interval="5m",
        requested_start=start,
        requested_end=end,
    )

    native_identity = _identity(one_minute, target_interval="1m")
    derived_identity = _identity(five_minute, target_interval="5m")

    assert len(one_minute) == 10
    assert len(five_minute) == 2
    assert (
        five_minute[0].open,
        five_minute[0].high,
        five_minute[0].low,
        five_minute[0].close,
        five_minute[0].volume,
    ) == pytest.approx((2.0, 2.14, 1.9, 2.09, 60))
    assert native_identity.dataset_identity != derived_identity.dataset_identity
    assert native_identity.range_identity != derived_identity.range_identity
    assert _identity(one_minute, target_interval="1m") == native_identity
    assert _identity(five_minute, target_interval="5m") == derived_identity


def test_every_transformation_input_and_result_content_invalidates_identity():
    source = _source_candles()
    five_minute = resample_ohlcv_candles(
        source,
        source_interval="1m",
        target_interval="5m",
        requested_start=source[0].timestamp,
        requested_end=source[0].timestamp + timedelta(minutes=10),
    )
    baseline = _identity(five_minute, target_interval="5m")
    fields = {
        "source_dataset_identity": "different-source-dataset",
        "source_range_identity": "different-source-range",
        "source_interval": "2m",
        "target_interval": "15m",
        "algorithm": "different-aggregation",
        "algorithm_version": "v2",
        "aggregation_boundary": "range_start_aligned",
        "aggregation_timezone": "Europe/Berlin",
        "requested_start": source[0].timestamp + timedelta(minutes=1),
        "requested_end": source[0].timestamp + timedelta(minutes=11),
        "candles": five_minute[:-1],
    }
    for field, value in fields.items():
        payload = {
            "source_dataset_identity": "source-dataset-identity",
            "source_range_identity": "source-range-identity",
            "source_interval": "1m",
            "target_interval": "5m",
            "algorithm": "ohlcv_utc_bucket_aggregation",
            "algorithm_version": "v1",
            "aggregation_boundary": "utc_epoch_aligned",
            "aggregation_timezone": "UTC",
            "requested_start": source[0].timestamp,
            "requested_end": source[0].timestamp + timedelta(minutes=10),
            "candles": five_minute,
        }
        payload[field] = value
        changed = derived_interval_identity(**payload)
        assert changed.dataset_identity != baseline.dataset_identity, field
        assert changed.range_identity != baseline.range_identity, field


def test_derived_identity_separates_preprocessing_and_trial_reuse():
    source = _source_candles()
    five_minute = resample_ohlcv_candles(
        source,
        source_interval="1m",
        target_interval="5m",
        requested_start=source[0].timestamp,
        requested_end=source[0].timestamp + timedelta(minutes=10),
    )
    native = _identity(source, target_interval="1m")
    derived = _identity(five_minute, target_interval="5m")

    def trial_key(dataset: str, range_id: str) -> str:
        return trial_cache_identity(
            dataset_identity=dataset,
            range_identity=range_id,
            benchmark_identity=None,
            configuration_identity="configuration",
            engine_configuration_identity="engine-configuration",
            engine_identity="engine",
            build_identity="build",
            evidence_schema_identity="evidence/v1",
        )

    def prepared_key(dataset: str, range_id: str) -> str:
        return preprocessing_identity(
            dataset_identity=dataset,
            range_identity=range_id,
            interval="5m" if dataset == derived.dataset_identity else "1m",
            classifier_version="classifier/v1",
            indicator_inputs={"atr_period": 3},
            range_lookback_bars=4,
            repository_root="archive",
        )

    assert trial_key(derived.dataset_identity, derived.range_identity) == trial_key(
        derived.dataset_identity, derived.range_identity
    )
    assert trial_key(derived.dataset_identity, derived.range_identity) != trial_key(
        native.dataset_identity, native.range_identity
    )
    assert prepared_key(derived.dataset_identity, derived.range_identity) != prepared_key(
        native.dataset_identity, native.range_identity
    )


def test_resampling_rejects_an_incomplete_interior_bucket():
    source = _source_candles()
    with pytest.raises(ValueError, match="incomplete source bucket"):
        resample_ohlcv_candles(
            source[:4] + source[5:],
            source_interval="1m",
            target_interval="5m",
            requested_start=source[0].timestamp,
            requested_end=source[0].timestamp + timedelta(minutes=10),
        )


def test_legacy_resampled_artifact_is_exploratory_for_native_interval_gates():
    decision = classify_interval_evidence(
        {
            "dataset_identity": "source-dataset-identity",
            "range_identity": "source-range-identity",
            "source_interval": "1m",
            "replay_interval": "5m",
            "resampled_from_exact_source_rows": True,
        },
        required_interval="1m",
    )

    assert decision.classification == "EXPLORATORY"
    assert decision.comparison_compatible is False
    assert decision.finalist_eligible is False
    assert decision.candidate_eligible is False
    assert "legacy resampled artifact retains the source identity" in decision.reason


def test_derived_five_minute_artifact_cannot_satisfy_native_one_minute_requirement():
    decision = classify_interval_evidence(
        {
            "dataset_identity": "derived-five-minute-dataset",
            "range_identity": "derived-five-minute-range",
            "source_dataset_identity": "source-dataset-identity",
            "source_range_identity": "source-range-identity",
            "source_interval": "1m",
            "replay_interval": "5m",
        },
        required_interval="1m",
    )

    assert decision.classification == "EXPLORATORY"
    assert decision.comparison_compatible is False
    assert decision.finalist_eligible is False
    assert decision.candidate_eligible is False
    assert "cannot satisfy native 1m evidence" in decision.reason
