"""Produce standalone Ticket 16 evidence from a backend-owned archive slice.

This module intentionally has no holdout loader.  It snapshots exactly the
development interval, then binds the resulting evidence to the Search trial
and project identities supplied by the backend integration boundary.
"""

from __future__ import annotations

import copy
from collections.abc import Callable, Mapping
from dataclasses import dataclass, replace
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from gridlab.core.models import Candle
from gridlab.data.binance_panel import load_production_snapshot_candles
from gridlab.research.development_holdout import (
    derive_window_contract,
    split_records,
)
from gridlab.research.execution_identity import execution_configuration_identity
from gridlab.research.walk_forward import (
    ROLLING_FOLDS,
    TEST_MONTHS,
    TRAIN_MONTHS,
    walk_forward_evidence,
)


TICKET16_ARTIFACT_KIND = "ticket16-standalone-development/v1"
DEVELOPMENT_INTERVAL_POLICY = "ticket16-production-strict-snapshot/v1"


@dataclass(frozen=True)
class Ticket16CandidateIdentity:
    """Immutable project/Search identity required to publish candidate evidence."""

    project_id: str
    selection_id: str
    search_job_id: str
    trial_ordinal: int
    search_family_identity: str
    candidate_configuration_identity: str
    engine_configuration_identity: str
    source_dataset_identity: str
    source_range_identity: str
    development_dataset_identity: str = ""
    development_range_identity: str = ""


def _utc(value: datetime) -> datetime:
    if value.tzinfo is None or value.utcoffset() is None:
        return value.replace(tzinfo=timezone.utc)
    return value.astimezone(timezone.utc)


def _record_dict(candle: Candle) -> dict[str, Any]:
    return {
        "timestamp": _utc(candle.timestamp),
        "open": candle.open,
        "high": candle.high,
        "low": candle.low,
        "close": candle.close,
        "volume": candle.volume,
    }


def _development_only_contract(contract: dict[str, Any]) -> dict[str, Any]:
    result = copy.deepcopy(contract)
    development = result["development"]
    locked = result["locked_holdout"]
    development_identity = development["dataset_identity"]
    development_range = development["range_identity"]
    development_sequence = development["sequence_identity"]
    result["locked_holdout"] = {
        key: locked[key]
        for key in ("start", "end_exclusive", "required_months")
        if key in locked
    }
    result["locked_holdout"].update(
        status="NOT_EVALUATED", values_read=False, values_exposed=False
    )
    result["source_dataset_identity"] = development_identity
    result["source_sequence_identity"] = development_sequence
    source = result["source"]
    result["source"] = {
        key: source[key]
        for key in ("start", "end_exclusive", "range_identity")
        if key in source
    }
    result["source"].update(
        dataset_identity=development_identity,
        sequence_identity=development_sequence,
        records_scope="development_only",
    )
    result["development_snapshot"] = {
        "start": development["start"],
        "end_exclusive": development["end_exclusive"],
        "dataset_identity": development_identity,
        "range_identity": development_range,
        "sequence_identity": development_sequence,
    }
    result["holdout_exposed"] = False
    return result


def build_ticket16_candidate_artifact(
    *,
    identity: Ticket16CandidateIdentity,
    base_configuration: Mapping[str, Any],
    search_space: Mapping[str, list[Any]],
    candidate_configurations: list[dict[str, Any]],
    development_records: list[Candle],
    source_start: datetime,
    source_end_exclusive: datetime,
    source_dataset_identity: str,
    source_range_identity: str,
    symbol: str,
    interval: str,
    calendar: dict[str, Any] | None = None,
    progress: Callable[[str, float], None] | None = None,
    evidence_runner: Callable[..., dict[str, Any]] = walk_forward_evidence,
) -> dict[str, Any]:
    """Run Ticket 16 against development candles and return an identity-bound artifact.

    ``development_records`` must already be the backend's strict production
    snapshot ending at the development boundary. The explicit boundary and
    fold-derived contract are checked before any engine call.
    """
    if (
        not identity.project_id
        or not identity.search_job_id
        or identity.trial_ordinal < 0
    ):
        raise ValueError("exact project and Search trial identity is required")
    if not identity.search_family_identity:
        raise ValueError("Search family identity is required")
    if (
        not identity.candidate_configuration_identity
        or not identity.engine_configuration_identity
    ):
        raise ValueError("candidate and engine configuration identities are required")
    if not identity.source_dataset_identity or not identity.source_range_identity:
        raise ValueError("selected source dataset and range identities are required")
    if (
        source_dataset_identity != identity.source_dataset_identity
        or source_range_identity != identity.source_range_identity
    ):
        raise ValueError("producer source identities do not match the Search binding")
    start = _utc(source_start)
    end = _utc(source_end_exclusive)
    expected = derive_window_contract(
        start,
        training_months=TRAIN_MONTHS,
        rolling_folds=ROLLING_FOLDS,
        test_months=TEST_MONTHS,
    )
    if end.isoformat() != expected["source"]["end_exclusive"]:
        raise ValueError(
            "project data range does not match Ticket 16 fold and holdout geometry"
        )
    development_end = datetime.fromisoformat(expected["development"]["end_exclusive"])
    if not development_records:
        raise ValueError("backend development snapshot is empty")
    record_times = [_utc(candle.timestamp) for candle in development_records]
    if record_times != sorted(record_times) or len(record_times) != len(
        set(record_times)
    ):
        raise ValueError(
            "backend development snapshot timestamps are not strictly ordered"
        )
    if any(not start <= stamp < development_end for stamp in record_times):
        raise ValueError(
            "backend snapshot contains a candle outside the development interval"
        )

    split = split_records(
        development_records,
        training_months=TRAIN_MONTHS,
        rolling_folds=ROLLING_FOLDS,
        test_months=TEST_MONTHS,
        source_start=start,
        source_end=end,
        source_origin_identity=source_dataset_identity,
        source_dataset_identity=source_dataset_identity,
        symbol=symbol,
        interval=interval,
        derivation_policy=DEVELOPMENT_INTERVAL_POLICY,
        calendar=calendar,
    )
    contract = _development_only_contract(split.contract)
    if contract["development"]["status"] != "READY":
        missing = contract["development"].get("missing_months") or []
        raise ValueError(
            "backend development snapshot does not contain every required calendar month"
            + (f": {', '.join(missing)}" if missing else "")
        )
    # The caller binds the identity to the selected source. Verify that the
    # supplied development identity is the one derived from the exact records.
    bound_identity = replace(
        identity,
        development_dataset_identity=contract["development"]["dataset_identity"],
        development_range_identity=contract["development"]["range_identity"],
    )
    base = copy.deepcopy(dict(base_configuration))
    data = copy.deepcopy(base.get("data") or {})
    data.update(
        kind="dataframe",
        records=[_record_dict(candle) for candle in development_records],
        start=expected["source"]["start"],
        end_exclusive=expected["source"]["end_exclusive"],
        dataset_identity=bound_identity.development_dataset_identity,
        source_dataset_identity=bound_identity.development_dataset_identity,
        range_identity=bound_identity.development_range_identity,
        interval=interval,
    )
    base["data"] = data
    base["development_holdout_contract"] = contract
    runner_kwargs: dict[str, Any] = {
        "objective": "deflated_sharpe",
        "candidate_configurations": copy.deepcopy(candidate_configurations),
        "methodology_context": {
            "candidate_configuration_identity": identity.candidate_configuration_identity,
            "development_search": {
                "schema": "ticket60-search-candidate-binding/v1",
                "search_job_id": identity.search_job_id,
                "trial_ordinal": identity.trial_ordinal,
                "search_family_identity": identity.search_family_identity,
                "candidate_configuration_identity": identity.candidate_configuration_identity,
                "engine_configuration_identity": identity.engine_configuration_identity,
            },
        },
    }
    if progress is not None:
        runner_kwargs["progress"] = progress
    evidence = evidence_runner(base, dict(search_space), **runner_kwargs)
    expected_execution_identity = execution_configuration_identity(
        base,
        development_dataset_identity=contract["development"]["dataset_identity"],
        interval=interval,
    )
    evidence_identity = evidence.get("identity")
    if (
        not isinstance(evidence_identity, dict)
        or evidence_identity.get("execution_configuration_identity")
        != expected_execution_identity
    ):
        raise ValueError(
            "Ticket 16 execution identity does not match the candidate configuration and development snapshot"
        )
    evidence_window = evidence.get("data_window_contract")
    evidence_methodology = evidence.get("methodology")
    evidence_development = (
        evidence_window.get("development")
        if isinstance(evidence_window, dict)
        else None
    )
    evidence_source = (
        evidence_window.get("source") if isinstance(evidence_window, dict) else None
    )
    evidence_locked = (
        evidence_window.get("locked_holdout")
        if isinstance(evidence_window, dict)
        else None
    )
    evidence_search = (
        evidence_methodology.get("development_search")
        if isinstance(evidence_methodology, dict)
        else None
    )
    evidence_candidate = (
        evidence_methodology.get("candidate_configuration")
        if isinstance(evidence_methodology, dict)
        else None
    )
    expected_search_binding = runner_kwargs["methodology_context"]["development_search"]
    if (
        not isinstance(evidence_development, dict)
        or evidence_development.get("dataset_identity")
        != bound_identity.development_dataset_identity
        or evidence_development.get("range_identity")
        != bound_identity.development_range_identity
        or not isinstance(evidence_source, dict)
        or evidence_source.get("records_scope") != "development_only"
        or not isinstance(evidence_locked, dict)
        or evidence_locked.get("values_read") is not False
        or evidence_locked.get("values_exposed") is not False
        or evidence_search != expected_search_binding
        or not isinstance(evidence_candidate, dict)
        or evidence_candidate.get("identity")
        != identity.candidate_configuration_identity
    ):
        raise ValueError(
            "Ticket 16 evidence does not preserve the candidate binding and development-only data contract"
        )
    artifact = {
        "artifact_kind": TICKET16_ARTIFACT_KIND,
        "data_role": "development",
        **identity.__dict__,
        "source_dataset_identity": source_dataset_identity,
        "source_range_identity": source_range_identity,
        "development_interval_policy": DEVELOPMENT_INTERVAL_POLICY,
        "development_dataset_identity": bound_identity.development_dataset_identity,
        "development_range_identity": bound_identity.development_range_identity,
        "execution_configuration_identity": expected_execution_identity,
        "search_candidate_binding": runner_kwargs["methodology_context"][
            "development_search"
        ],
        "evidence": evidence,
    }
    return artifact


def produce_ticket16_candidate_artifact(
    *,
    identity: Ticket16CandidateIdentity,
    base_configuration: Mapping[str, Any],
    search_space: Mapping[str, list[Any]],
    candidate_configurations: list[dict[str, Any]],
    selection: Any,
    archive_repository: Any,
    calendar: dict[str, Any] | None = None,
    progress: Callable[[str, float], None] | None = None,
    evidence_runner: Callable[..., dict[str, Any]] = walk_forward_evidence,
) -> dict[str, Any]:
    """Resolve only the production development snapshot, then produce evidence.

    ``archive_repository`` is the existing production archive repository
    (``StudioProductionPanelRepository``). Its strict snapshot API verifies the
    selected archive range; the loader receives only ``development_end``.
    """
    if getattr(selection, "role", None) != "strict_replay":
        raise ValueError(
            "Ticket 16 requires the project's strict-replay data selection"
        )
    if getattr(selection, "dataset_identity", None) is None:
        raise ValueError("project development dataset identity is unavailable")
    if getattr(selection, "range_identity", None) is None:
        raise ValueError("project development range identity is unavailable")
    if getattr(selection, "dataset_id", None) is None:
        raise ValueError("backend production dataset id is unavailable")
    if getattr(selection, "project_id", None) != identity.project_id:
        raise ValueError("development selection belongs to another project")
    if getattr(selection, "selection_id", None) != identity.selection_id:
        raise ValueError(
            "candidate binding does not match the project's exact data selection"
        )
    if (
        selection.dataset_identity != identity.source_dataset_identity
        or selection.range_identity != identity.source_range_identity
    ):
        raise ValueError(
            "candidate binding does not match the project's development selection"
        )
    start = _utc(selection.requested_start)
    end = _utc(selection.requested_end)
    window = derive_window_contract(
        start,
        training_months=TRAIN_MONTHS,
        rolling_folds=ROLLING_FOLDS,
        test_months=TEST_MONTHS,
    )
    if end.isoformat() != window["source"]["end_exclusive"]:
        raise ValueError(
            "selected range does not match Ticket 16's declared calendar geometry"
        )
    development_end = datetime.fromisoformat(window["development"]["end_exclusive"])
    snapshot = archive_repository.create_snapshot(
        selection.dataset_id, start, development_end
    )
    manifest_path = snapshot.get("manifest_path")
    if not isinstance(manifest_path, str):
        raise ValueError("verified development snapshot manifest path is unavailable")
    records = load_production_snapshot_candles(Path(manifest_path))
    return build_ticket16_candidate_artifact(
        identity=identity,
        base_configuration=base_configuration,
        search_space=search_space,
        candidate_configurations=candidate_configurations,
        development_records=records,
        source_start=start,
        source_end_exclusive=end,
        source_dataset_identity=selection.dataset_identity,
        source_range_identity=selection.range_identity,
        symbol=selection.symbol,
        interval=selection.interval,
        calendar=calendar,
        progress=progress,
        evidence_runner=evidence_runner,
    )
