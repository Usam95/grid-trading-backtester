"""Exact Search-candidate binding for Ticket 17 robustness evidence.

The browser supplies no configuration, identity, symbol, or window. The backend
rebuilds the reviewed Search trial's effective configuration, proves that its
identity equals the trial's recorded engine identity, converts it to the
``BacktestRequest`` form consumed by the Ticket 17 producer, and proves engine
parity between the two forms before any durable job is submitted or reused.

Conversion fails closed: a submitted key that the target model would ignore is
rejected, and every submitted value must survive the round trip unchanged.
"""

from __future__ import annotations

import copy
import json
import math
import types
import typing
from dataclasses import dataclass
from typing import Any

from pydantic import BaseModel

from backend.gridlab_runs import build_gridlab_run_configuration_preview
from backend.panel_robustness_jobs import (
    PANEL_ROBUSTNESS_JOB_CODE_IDENTITY,
    identity_for,
    resolve_panel_robustness_request,
)
from backend.schemas import (
    BacktestRequest,
    GridLabRunRequest,
    PanelRobustnessCandidateBinding,
    PanelRobustnessCalendarReadiness,
    PanelRobustnessFoldSelectionContract,
    PanelRobustnessJobIdentity,
    PanelRobustnessJobRequest,
    ResearchDataSelection,
    ResearchSearchJob,
)
from gridlab.api.facade import BacktestSpec
from gridlab.canonical._identity import content_identity
from gridlab.research.execution_identity import execution_configuration_identity
from gridlab.research.parameter_space import APPROVED_RESEARCH_PARAMETER_PATHS
from gridlab.research.qualification_policy import QUALIFICATION_POLICY_ID


class CandidateBindingError(ValueError):
    """The selected candidate cannot be bound to a durable Ticket 17 job."""


class UnmappedFieldError(CandidateBindingError):
    """A submitted field has no mapping and would be silently ignored."""


class LosslessConversionError(CandidateBindingError):
    """A submitted value does not survive the BacktestRequest round trip."""


class EngineIdentityMismatchError(CandidateBindingError):
    """The rebuilt effective configuration is not the trial's engine identity."""


class EngineParityError(CandidateBindingError):
    """The two request forms would execute different engine specifications."""


MAX_FOLD_LOCAL_CANDIDATES = 32


@dataclass(frozen=True)
class CandidatePanelBinding:
    request: PanelRobustnessJobRequest
    binding: PanelRobustnessCandidateBinding
    identity: PanelRobustnessJobIdentity
    calendar_readiness: PanelRobustnessCalendarReadiness


def _model_class(annotation: Any) -> type[BaseModel] | None:
    origin = typing.get_origin(annotation)
    if origin is list:
        args = typing.get_args(annotation)
        return _model_class(args[0]) if args else None
    options = (
        typing.get_args(annotation)
        if origin in (typing.Union, types.UnionType)
        else (annotation,)
    )
    for option in options:
        if typing.get_origin(option) is None and isinstance(option, type):
            if issubclass(option, BaseModel):
                return option
    return None


def _assert_mapped(value: Any, model: type[BaseModel], path: str) -> None:
    if isinstance(value, list):
        for index, item in enumerate(value):
            _assert_mapped(item, model, f"{path}[{index}]")
        return
    if not isinstance(value, dict):
        return
    for key, item in value.items():
        child = f"{path}.{key}" if path else str(key)
        if key not in model.model_fields:
            raise UnmappedFieldError(
                f"{child} has no BacktestRequest mapping and would be ignored"
            )
        child_model = _model_class(model.model_fields[key].annotation)
        if child_model is not None and item is not None:
            _assert_mapped(item, child_model, child)


def _assert_preserved(submitted: Any, dumped: Any, path: str) -> None:
    if submitted is None:
        return
    if isinstance(submitted, dict):
        if not isinstance(dumped, dict):
            raise LosslessConversionError(f"{path} lost its structure")
        for key, item in submitted.items():
            if item is None:
                continue
            if key not in dumped:
                raise LosslessConversionError(f"{path}.{key} was dropped")
            _assert_preserved(item, dumped[key], f"{path}.{key}")
        return
    if isinstance(submitted, list):
        if not isinstance(dumped, list) or len(dumped) != len(submitted):
            raise LosslessConversionError(f"{path} changed length")
        for index, (left, right) in enumerate(zip(submitted, dumped)):
            _assert_preserved(left, right, f"{path}[{index}]")
        return
    if submitted != dumped:
        raise LosslessConversionError(
            f"{path} changed from {submitted!r} to {dumped!r}"
        )


def effective_spec_to_backtest_request(effective: dict[str, Any]) -> BacktestRequest:
    """Convert a reviewed effective GridLab configuration without losing a field."""
    if not isinstance(effective.get("symbol"), str) or not effective["symbol"]:
        raise CandidateBindingError("the effective configuration has no bound symbol")
    spec = copy.deepcopy(effective)
    _assert_mapped(spec, BacktestRequest, "")
    request = BacktestRequest.model_validate(spec)
    _assert_preserved(spec, request.model_dump(exclude_none=True), "")
    return request


def assert_engine_parity(effective: dict[str, Any], request: BacktestRequest) -> None:
    """Prove both request forms produce the identical canonical engine spec."""
    expected = BacktestSpec.from_dict(copy.deepcopy(effective))
    actual = BacktestSpec.from_dict(request.to_spec())
    if expected != actual:
        raise EngineParityError(
            "the BacktestRequest form would execute a different engine specification"
        )


def _fold_selection_contract(
    *,
    search_job: ResearchSearchJob | None,
    project_id: str,
    candidate_ordinal: int,
    candidate_configuration_identity: str,
    selection: ResearchDataSelection,
    selected_trial: Any | None = None,
) -> dict[str, Any]:
    """Bind Search space separately from its frozen selected configuration."""
    if search_job is None:
        raise CandidateBindingError(
            "backend Search plan is unavailable; independent fold-local candidates cannot be bound"
        )
    preview = search_job.preview
    identity = search_job.identity
    if search_job.project_id != project_id or identity.project != project_id:
        raise CandidateBindingError("Search family belongs to a different project")
    if (
        preview.dataset_identity != selection.dataset_identity
        or preview.range_identity != selection.range_identity
        or identity.dataset != selection.dataset_identity
        or identity.range != selection.range_identity
    ):
        raise CandidateBindingError(
            "Search data identities no longer match the project's current selection"
        )
    if not preview.family_identity or not identity.request:
        raise CandidateBindingError("Search family or request identity is missing")
    parameter_space = {
        domain.path: copy.deepcopy(domain.values)
        for domain in preview.normalized_domains
    }
    if any(
        not isinstance(values, list) or not values
        for values in parameter_space.values()
    ):
        raise CandidateBindingError(
            "Search plan contains an empty normalized parameter domain"
        )
    fixed_assumption_paths = sorted(
        set(parameter_space) - set(APPROVED_RESEARCH_PARAMETER_PATHS)
    )
    if fixed_assumption_paths:
        raise CandidateBindingError(
            "Search plan varies fixed evidence assumptions or operational ceilings: "
            + ", ".join(fixed_assumption_paths)
        )
    selected_trial = selected_trial or next(
        (trial for trial in search_job.trials if trial.ordinal == candidate_ordinal),
        None,
    )
    if (
        selected_trial is None
        or selected_trial.configuration_identity != candidate_configuration_identity
    ):
        raise CandidateBindingError(
            "selected candidate does not match the backend Search trial ledger"
        )
    selected_parameters = getattr(selected_trial, "parameters", {})
    if not isinstance(selected_parameters, dict) or set(selected_parameters) != set(
        parameter_space
    ):
        raise CandidateBindingError(
            "selected candidate parameters do not match the normalized Search plan"
        )
    if any(
        value not in parameter_space[path]
        for path, value in selected_parameters.items()
    ):
        raise CandidateBindingError(
            "selected candidate parameters fall outside the normalized Search plan"
        )

    normalized_domains = [
        (
            path,
            sorted(
                values,
                key=lambda value: json.dumps(
                    value, sort_keys=True, default=str, separators=(",", ":")
                ),
            ),
        )
        for path, values in sorted(parameter_space.items())
    ]
    total_candidates = math.prod(len(values) for _, values in normalized_domains)
    sample_count = min(total_candidates, MAX_FOLD_LOCAL_CANDIDATES)
    sample_indexes = (
        [
            round(index * (total_candidates - 1) / (sample_count - 1))
            for index in range(sample_count)
        ]
        if sample_count > 1
        else list(range(sample_count))
    )
    candidates: list[dict[str, Any]] = []
    for flat_index in sample_indexes:
        remainder = flat_index
        candidate: dict[str, Any] = {}
        for path, values in reversed(normalized_domains):
            candidate[path] = values[remainder % len(values)]
            remainder //= len(values)
        candidates.append({path: candidate[path] for path, _ in normalized_domains})
    independent_pool = (
        preview.execution_mode == "parameter_search" and total_candidates >= 2
    )

    parameter_space_identity = content_identity(
        "ticket113-parameter-space/v1", parameter_space
    )
    selection_policy = {
        "name": "fold-local-grid-search/v1",
        "objective": "deflated_sharpe",
        "maximize": True,
        "candidate_source": (
            "normalized_search_parameter_space/v1"
            if preview.execution_mode == "parameter_search"
            else "selected_search_candidate/v1"
        ),
        "candidate_limit": MAX_FOLD_LOCAL_CANDIDATES,
        "candidate_sampling": "evenly-spaced-canonical-parameter-product/v1",
        "training_boundary": "training_end_at_test_start_exclusive/v1",
        "tie_break": "canonical-parameter-json-ascending/v1",
        "search_results_used_for_candidate_pool": False,
        "static_feasibility_used_for_candidate_pool": False,
        "candidate_count": len(candidates),
        "candidate_pool_result_independent": independent_pool,
    }
    candidates_identity = content_identity(
        "ticket113-candidate-configurations/v1",
        {
            "parameter_space_identity": parameter_space_identity,
            "selection_policy": selection_policy,
            "candidate_configurations": candidates,
        },
    )
    selection_policy_identity = content_identity(
        "ticket113-selection-policy/v1",
        {
            "selection_policy": selection_policy,
            "parameter_space_identity": parameter_space_identity,
            "candidate_configurations_identity": candidates_identity,
        },
    )
    return {
        "schema": "ticket113-fold-selection-contract/v1",
        "search_family_identity": preview.family_identity,
        "search_request_identity": identity.request,
        "search_dataset_identity": preview.dataset_identity,
        "search_range_identity": preview.range_identity,
        "search_range_start": selection.requested_start,
        "search_range_end_exclusive": selection.requested_end,
        "parameter_space": parameter_space,
        "parameter_space_identity": parameter_space_identity,
        "candidate_configurations": candidates,
        "candidate_configurations_identity": candidates_identity,
        "candidate_configuration_identity": candidate_configuration_identity,
        "selection_policy": selection_policy,
        "selection_policy_identity": selection_policy_identity,
        "candidate_pool_source": (
            "normalized_search_parameter_space/v1"
            if independent_pool
            else "frozen_configuration/v1"
        ),
        "candidate_pool_result_independent": independent_pool,
    }


def bind_candidate_panel_job(
    *,
    project_id: str,
    job_id: str,
    candidate_ordinal: int,
    result_id: str,
    trial_configuration_identity: str,
    trial_engine_configuration_identity: str,
    trial_request: GridLabRunRequest,
    configuration_defaults: Any,
    selection: ResearchDataSelection,
    archive: dict[str, Any],
    search_job: ResearchSearchJob | None = None,
    selected_trial: Any | None = None,
    qualification_track: str = "symbol_specific",
    qualification_policy_id: str = QUALIFICATION_POLICY_ID,
) -> CandidatePanelBinding:
    """Derive the exact Ticket 17 request and identity for one Search candidate."""
    if (
        trial_request.dataset_identity != selection.dataset_identity
        or trial_request.range_identity != selection.range_identity
    ):
        raise CandidateBindingError(
            "the trial is not bound to the project's current data selection"
        )
    preview = build_gridlab_run_configuration_preview(
        trial_request,
        configuration_defaults,
        symbol=selection.symbol,
        base_asset=selection.base_asset,
        quote_asset=selection.quote_asset,
    )
    if preview.effective_identity != trial_engine_configuration_identity:
        raise EngineIdentityMismatchError(
            "the rebuilt effective configuration does not match the trial's engine identity"
        )
    base = effective_spec_to_backtest_request(preview.effective)
    assert_engine_parity(preview.effective, base)
    fold_selection = _fold_selection_contract(
        search_job=search_job,
        project_id=project_id,
        candidate_ordinal=candidate_ordinal,
        candidate_configuration_identity=trial_configuration_identity,
        selection=selection,
        selected_trial=selected_trial,
    )

    window_request = PanelRobustnessJobRequest(
        qualification_track=typing.cast(
            typing.Literal["symbol_specific", "cross_symbol_generalization"],
            qualification_track,
        ),
        qualification_policy_id=typing.cast(
            typing.Literal["candidate-qualification-policy/v1"], qualification_policy_id
        ),
        base=base,
        dataset_id=selection.dataset_id,
        start=selection.requested_start,
        end=selection.requested_end,
    )
    try:
        resolved = resolve_panel_robustness_request(
            window_request, archive, candidate_calendar=True
        )
    except ValueError as exc:
        raise CandidateBindingError(str(exc)) from exc
    if resolved.proposed_symbol != selection.symbol.upper():
        raise CandidateBindingError(
            "the archive dataset symbol does not match the bound data selection"
        )
    proposed = next(
        (item for item in resolved.symbols if item.symbol == resolved.proposed_symbol),
        None,
    )
    if proposed is None:
        raise CandidateBindingError(
            "the bound symbol is absent from the resolved production panel"
        )
    calendar_readiness = PanelRobustnessCalendarReadiness.model_validate(
        resolved.resampling_contract["calendar_readiness"]
    )
    panel_execution_identity = content_identity(
        "ticket59-candidate-panel-execution/v1",
        {
            "engine_execution_identity": execution_configuration_identity(
                base.to_spec(),
                development_dataset_identity=None,
                interval=None,
            ),
            "calendar_identity": calendar_readiness.calendar_identity,
            "analysis_interval": window_request.analysis_interval,
        },
    )

    binding = PanelRobustnessCandidateBinding(
        project_id=project_id,
        job_id=job_id,
        candidate_ordinal=candidate_ordinal,
        result_id=result_id,
        candidate_configuration_identity=trial_configuration_identity,
        engine_configuration_identity=trial_engine_configuration_identity,
        panel_execution_identity=panel_execution_identity,
        calendar_identity=calendar_readiness.calendar_identity,
        dataset_identity=selection.dataset_identity,
        range_identity=selection.range_identity,
        producer_identity=PANEL_ROBUSTNESS_JOB_CODE_IDENTITY,
        qualification_track=typing.cast(
            typing.Literal["symbol_specific", "cross_symbol_generalization"],
            qualification_track,
        ),
        qualification_policy_id=typing.cast(
            typing.Literal["candidate-qualification-policy/v1"], qualification_policy_id
        ),
        fold_selection=PanelRobustnessFoldSelectionContract.model_validate(
            fold_selection
        ),
    )
    request = window_request.model_copy(update={"candidate_binding": binding})
    return CandidatePanelBinding(
        request=request,
        binding=binding,
        identity=identity_for(resolved, binding),
        calendar_readiness=calendar_readiness,
    )
