"""Backend-owned planning primitives for Research Studio V2 Ticket 56.

This module deliberately contains no browser policy and no optimizer. It turns
the saved regime-aware configuration plus typed domains into a deterministic,
bounded trial family. Execution is supplied by the application worker so the
same canonical Grid Lab evidence path is used for both execution modes.
"""

from __future__ import annotations

import copy
import itertools
import json
import math
import re
from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation
from typing import Any

from backend.research_configurations import (
    _definition_is_active,
    _identity as configuration_identity,
    _path_set,
    build_catalogue,
    build_review,
)
from backend.gridlab_runs import (
    GRIDLAB_RUN_EVIDENCE_SCHEMA_VERSION,
    build_gridlab_run_configuration_preview,
    build_gridlab_studio_configuration,
)
from backend.research_cache import trial_cache_identity
from backend import __version__ as STUDIO_VERSION
from backend.schemas import (
    ResearchBenchmarkSelection,
    ResearchConfigurationPreviewRequest,
    ResearchConfigurationRecord,
    ResearchDataSelection,
    ResearchProject,
    ResearchSearchDomain,
    ResearchSearchIdentity,
    ResearchSearchJob,
    ResearchSearchPreview,
    ResearchSearchRequest,
    ResearchSearchTrial,
    ResearchStaticFeasibility,
)
from backend.research_static_feasibility import review_static_grid_feasibility

from gridlab.canonical._identity import content_identity
from gridlab._version import __version__ as GRIDLAB_VERSION


SEARCH_HEARTBEAT_STALE_AFTER_SECONDS = 60
MAX_RAW_COMBINATIONS = 10_000
MAX_DOMAIN_VALUES = 256
DEFAULT_SEED = 18_018
SEARCH_ENGINE_IDENTITY = f"gridlab-engine/{GRIDLAB_VERSION}"
SEARCH_BUILD_IDENTITY = f"gridlab-studio-backend/{STUDIO_VERSION}"
SEARCH_DETERMINISTIC_POLICY = "lexicographic_bounded_enumeration/v1"


def trial_cache_key_for(
    *,
    selection: ResearchDataSelection,
    benchmark: ResearchBenchmarkSelection | None,
    trial: ResearchSearchTrial,
) -> str | None:
    """Build the exact reusable-trial identity after engine admission."""
    if trial.configuration_identity == "invalid" or not trial.planned_engine_configuration_identity:
        return None
    return trial_cache_identity(
        dataset_identity=selection.dataset_identity,
        range_identity=selection.range_identity,
        benchmark_identity=benchmark.selection_id if benchmark else None,
        configuration_identity=trial.configuration_identity,
        engine_configuration_identity=trial.planned_engine_configuration_identity,
        engine_identity=SEARCH_ENGINE_IDENTITY,
        build_identity=SEARCH_BUILD_IDENTITY,
        evidence_schema_identity=GRIDLAB_RUN_EVIDENCE_SCHEMA_VERSION,
    )


class SearchPlanError(ValueError):
    """A precise, pre-execution search admission failure."""


def _json_sort_key(value: Any) -> str:
    return json.dumps(value, sort_keys=True, separators=(",", ":"), default=str)


def _value_sort_key(value: Any) -> tuple[int, Any]:
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        return (0, float(value))
    return (1, _json_sort_key(value))


def _number(value: Any, *, field: str) -> Decimal:
    if isinstance(value, bool):
        raise SearchPlanError(f"{field} must be numeric, not boolean")
    try:
        number = Decimal(str(value))
    except (InvalidOperation, ValueError) as exc:
        raise SearchPlanError(f"{field} must be numeric") from exc
    if not number.is_finite():
        raise SearchPlanError(f"{field} must be finite")
    return number


def _normalise_value(value: Any) -> Any:
    if isinstance(value, Decimal):
        if value == value.to_integral_value():
            return int(value)
        return float(value)
    return value


def _field_capabilities(field: Any) -> tuple[str, list[str], list[str], list[str], list[str], bool]:
    """Read the complete backend-declared search contract for one field."""
    fields_set = getattr(field, "model_fields_set", set())
    value_type = getattr(field, "value_type", "number")
    if "value_type" not in fields_set:
        if field.allowed_values and all(isinstance(value, bool) for value in field.allowed_values):
            value_type = "boolean"
        elif field.allowed_values:
            value_type = "enum"
        elif field.unit in {"levels", "bars", "steps", "orders"}:
            value_type = "integer"
    units = list(getattr(field, "supported_units", None) or [field.unit])
    scales = list(getattr(field, "supported_scales", None) or ["linear"])
    resolutions = list(getattr(field, "supported_resolutions", None) or ["values"])
    mappings = list(getattr(field, "supported_mappings", None) or ["identity"])
    if "supported_resolutions" not in fields_set and value_type in {"integer", "number"}:
        resolutions = ["values", "step", "count"]
    if "supported_scales" not in fields_set and value_type == "number":
        scales = ["linear", "log"]
    nullable = bool(getattr(field, "nullable", False))
    return value_type, units, scales, resolutions, mappings, nullable


def _legal_numeric_bounds(field: Any) -> tuple[Decimal | None, Decimal | None, bool, bool]:
    """Extract machine-checkable bounds from the catalogue's legal-range fact."""
    text = str(getattr(field, "legal_range", "")).strip().lower()
    range_match = re.match(
        r"^\s*([+-]?(?:\d+(?:\.\d*)?|\.\d+))\s*[–-]\s*"
        r"([+-]?(?:\d+(?:\.\d*)?|\.\d+))",
        text,
    )
    if range_match:
        return (
            Decimal(range_match.group(1)),
            Decimal(range_match.group(2)),
            True,
            True,
        )
    greater_match = re.search(
        r"(?:greater than|more than)\s*([+-]?(?:\d+(?:\.\d*)?|\.\d+))",
        text,
    )
    if greater_match:
        return Decimal(greater_match.group(1)), None, False, True
    or_greater_match = re.search(
        r"([+-]?(?:\d+(?:\.\d*)?|\.\d+))\s+or\s+greater",
        text,
    )
    if or_greater_match:
        return Decimal(or_greater_match.group(1)), None, True, True
    return None, None, True, True


def _allowed_value_matches(value: Any, candidate: Any) -> bool:
    """Avoid Python's bool/int equality collapsing distinct enum values."""
    return type(value) is type(candidate) and value == candidate


def _validate_domain_value(
    value: Any,
    *,
    domain: ResearchSearchDomain,
    field: Any,
    value_type: str,
    nullable: bool,
    mapping: str,
) -> Any:
    if value is None:
        if nullable:
            return None
        raise SearchPlanError(f"{domain.path} does not allow null values")

    if value_type == "boolean":
        if not isinstance(value, bool):
            raise SearchPlanError(f"{domain.path} requires boolean values")
    elif value_type == "integer":
        number = _number(value, field=domain.path)
        if number != number.to_integral_value():
            raise SearchPlanError(f"{domain.path} requires whole-number values")
        value = int(number)
    elif value_type == "number":
        value = _normalise_value(_number(value, field=domain.path))
    elif value_type == "enum":
        if not any(
            _allowed_value_matches(value, candidate)
            for candidate in field.allowed_values
        ):
            raise SearchPlanError(
                f"{domain.path} contains unsupported value: {value!s}"
            )
    elif value_type == "action_set":
        if not isinstance(value, (list, tuple)) or not value:
            raise SearchPlanError(
                f"{domain.path} requires non-empty action-set values"
            )
        actions = list(value)
        if any(not isinstance(action, str) for action in actions):
            raise SearchPlanError(f"{domain.path} action-set values must be strings")
        if len(set(actions)) != len(actions):
            raise SearchPlanError(f"{domain.path} contains duplicate actions")
        unsupported = [
            action for action in actions if action not in field.allowed_values
        ]
        if unsupported:
            raise SearchPlanError(
                f"{domain.path} contains unsupported actions: {', '.join(unsupported)}"
            )
        if mapping == "canonical_actions":
            # The catalogue's allowed_values are the canonical action order.
            value = [
                action for action in field.allowed_values if action in actions
            ]
    else:  # pragma: no cover - catalogue schema prevents this branch
        raise SearchPlanError(f"{domain.path} has unsupported value type {value_type}")

    if value_type in {"integer", "number"}:
        number = _number(value, field=domain.path)
        minimum, maximum, minimum_inclusive, maximum_inclusive = _legal_numeric_bounds(
            field
        )
        if (
            minimum is not None
            and (number < minimum or (number == minimum and not minimum_inclusive))
        ) or (
            maximum is not None
            and (number > maximum or (number == maximum and not maximum_inclusive))
        ):
            raise SearchPlanError(
                f"{domain.path} contains out-of-range value {value!s}; "
                f"legal range is {field.legal_range}"
            )
    return value


def normalize_domain(
    domain: ResearchSearchDomain,
    *,
    field: Any,
) -> ResearchSearchDomain:
    """Expand one legal catalogue domain into a canonical sorted value list."""
    if field.fixed or not field.search_eligible:
        raise SearchPlanError(f"{domain.path} is fixed or not search eligible")
    value_type, supported_units, supported_scales, supported_resolutions, supported_mappings, nullable = _field_capabilities(field)
    unit = domain.unit or field.unit
    if unit not in supported_units:
        raise SearchPlanError(
            f"{domain.path} unit {unit!r} is unsupported; backend declares "
            f"{', '.join(supported_units)}"
        )
    mapping = domain.mapping or supported_mappings[0]
    if mapping not in supported_mappings:
        raise SearchPlanError(
            f"{domain.path} mapping {mapping!r} is unsupported; backend declares "
            f"{', '.join(supported_mappings)}"
        )
    if domain.scale not in supported_scales:
        raise SearchPlanError(
            f"{domain.path} scale {domain.scale!r} is unsupported; backend declares "
            f"{', '.join(supported_scales)}"
        )
    values: list[Any]
    if domain.values:
        if any(value is not None for value in (domain.start, domain.stop, domain.step, domain.resolution)):
            raise SearchPlanError(
                f"{domain.path} cannot combine discrete values with a numeric range"
            )
        if domain.scale != "linear":
            raise SearchPlanError(
                f"{domain.path} non-linear scale requires a numeric range, not discrete values"
            )
        if "values" not in supported_resolutions:
            raise SearchPlanError(
                f"{domain.path} does not support discrete value resolution"
            )
        values = [
            _validate_domain_value(
                value,
                domain=domain,
                field=field,
                value_type=value_type,
                nullable=nullable,
                mapping=mapping,
            )
            for value in copy.deepcopy(domain.values)
        ]
    else:
        if domain.start is None or domain.stop is None:
            raise SearchPlanError(
                f"{domain.path} needs values or numeric start and stop"
            )
        resolution_kind = "count" if domain.resolution is not None else "step"
        if resolution_kind not in supported_resolutions:
            raise SearchPlanError(
                f"{domain.path} does not support {resolution_kind} resolution"
            )
        if value_type not in {"integer", "number"}:
            raise SearchPlanError(
                f"{domain.path} {value_type} domains require discrete values"
            )
        start = _number(domain.start, field=f"{domain.path}.start")
        stop = _number(domain.stop, field=f"{domain.path}.stop")
        if domain.scale == "log" and (start <= 0 or stop <= 0):
            raise SearchPlanError(f"{domain.path} log domains must be positive")
        if domain.step is not None and domain.resolution is not None:
            raise SearchPlanError(f"{domain.path} cannot set both step and resolution")
        if domain.resolution is not None:
            count = domain.resolution
            if domain.scale == "log":
                ratio = (stop / start) ** (Decimal(1) / Decimal(count - 1))
                values = [
                    _normalise_value(start * (ratio**index)) for index in range(count)
                ]
            else:
                increment = (stop - start) / Decimal(count - 1)
                values = [_normalise_value(start + increment * index) for index in range(count)]
        else:
            step = _number(domain.step if domain.step is not None else 1, field=f"{domain.path}.step")
            if step <= 0 or stop < start:
                raise SearchPlanError(f"{domain.path} requires stop >= start and step > 0")
            values = []
            current = start
            while current <= stop:
                values.append(_normalise_value(current))
                current += step
                if len(values) > MAX_DOMAIN_VALUES:
                    raise SearchPlanError(
                        f"{domain.path} exceeds the {MAX_DOMAIN_VALUES}-value domain limit"
                    )
        values = [
            _validate_domain_value(
                value,
                domain=domain,
                field=field,
                value_type=value_type,
                nullable=nullable,
                mapping=mapping,
            )
            for value in values
        ]
    if not values:
        raise SearchPlanError(f"{domain.path} has no values")
    if len(values) > MAX_DOMAIN_VALUES:
        raise SearchPlanError(
            f"{domain.path} exceeds the {MAX_DOMAIN_VALUES}-value domain limit"
        )
    unique = {_json_sort_key(value) for value in values}
    if len(unique) != len(values):
        raise SearchPlanError(f"{domain.path} contains duplicate values")
    values = sorted(values, key=_value_sort_key)
    return domain.model_copy(
        deep=True,
        update={
            "values": values,
            "start": None,
            "stop": None,
            "step": None,
            "resolution": None,
            "unit": unit,
            "mapping": mapping,
        }
    )


def _flatten(value: dict[str, Any], prefix: str = "") -> dict[str, Any]:
    result: dict[str, Any] = {}
    for key, item in value.items():
        path = f"{prefix}.{key}" if prefix else key
        if isinstance(item, dict):
            result.update(_flatten(item, path))
        else:
            result[path] = item
    return result


def _review_for_values(
    values: dict[str, Any], *, project_id: str, selection: ResearchDataSelection
):
    return build_review(
        ResearchConfigurationPreviewRequest(values=values),
        project_id=project_id,
        selection=selection,
    )


def _identity_for_effective(
    project: ResearchProject,
    selection: ResearchDataSelection,
    effective: dict[str, Any],
) -> str:
    # Keep the exact namespace and input shape used by Ticket 54 records. This
    # makes selected-configuration mode prove it executed the bound identity.
    return configuration_identity(
        effective, project_id=project.id, selection=selection
    )


def _trial_request_for_identity(
    project: ResearchProject,
    selection: ResearchDataSelection,
    configuration: ResearchConfigurationRecord,
    trial: ResearchSearchTrial,
) -> Any:
    """Build the same canonical submission used by the execution worker."""
    values = copy.deepcopy(configuration.requested)
    for path, value in copy.deepcopy(trial.parameters).items():
        _path_set(values, path, copy.deepcopy(value))
    review = _review_for_values(values, project_id=project.id, selection=selection)
    if (
        not review.valid
        or not review.configuration_identity
        or review.configuration_identity != trial.configuration_identity
    ):
        raise SearchPlanError(
            f"generated trial {trial.ordinal} no longer matches its configuration identity"
        )
    from backend.schemas import GridLabRunRequest, GridLabRunSubmissionSpec

    return GridLabRunRequest(
        dataset_identity=selection.dataset_identity,
        range_identity=selection.range_identity,
        start=selection.requested_start,
        end=selection.requested_end,
        strict_replay=True,
        spec=GridLabRunSubmissionSpec.model_validate(review.effective),
    )


def _planned_engine_identity(
    project: ResearchProject,
    selection: ResearchDataSelection,
    configuration: ResearchConfigurationRecord,
    trial: ResearchSearchTrial,
) -> str:
    request = _trial_request_for_identity(project, selection, configuration, trial)
    return build_gridlab_run_configuration_preview(
        request,
        build_gridlab_studio_configuration(),
        symbol=selection.symbol,
    ).effective_identity


def build_search_plan(
    project: ResearchProject,
    selection: ResearchDataSelection | None,
    configuration: ResearchConfigurationRecord | None,
    benchmark: ResearchBenchmarkSelection | None,
    request: ResearchSearchRequest,
) -> tuple[ResearchSearchPreview, list[ResearchSearchTrial]]:
    errors: list[str] = []
    if selection is None:
        errors.append("bind a verified project data selection before running research")
    elif selection.project_id != project.id:
        errors.append("the data selection does not belong to this project")
    elif selection.role != "strict_replay" or selection.strict_replay_readiness != "ready":
        errors.append("strict replay data must be ready before execution")
    if configuration is None:
        errors.append("save a regime-aware configuration before running research")
    elif configuration.project_id != project.id:
        errors.append("the configuration does not belong to this project")
    if benchmark is None:
        errors.append("select and bind benchmark identities before running research")
    elif benchmark.project_id != project.id:
        errors.append("the benchmark selection does not belong to this project")
    if errors:
        # Identity fields remain explicit even for invalid plans, allowing the
        # UI to render the exact admission reasons without fabricating inputs.
        empty = ResearchSearchPreview(
            valid=False,
            project_id=project.id,
            project_revision=project.revision,
            execution_mode=request.execution_mode,
            engine_identity=SEARCH_ENGINE_IDENTITY,
            build_identity=SEARCH_BUILD_IDENTITY,
            dataset_identity=getattr(selection, "dataset_identity", ""),
            range_identity=getattr(selection, "range_identity", ""),
            configuration_identity=getattr(configuration, "configuration_id", ""),
            benchmark_identity=getattr(benchmark, "selection_id", None),
            raw_combination_count=0,
            evaluated_trial_budget=0,
            generated_trial_count=0,
            errors=errors,
        )
        return empty, []
    assert selection is not None and configuration is not None

    catalogue = build_catalogue(selection)
    fields = {field.path: field for field in catalogue.fields}
    normalized: list[ResearchSearchDomain] = []
    domain_by_path: dict[str, ResearchSearchDomain] = {}
    for domain in request.domains:
        if domain.path in domain_by_path:
            errors.append(f"duplicate search domain: {domain.path}")
            continue
        field = fields.get(domain.path)
        if field is None:
            errors.append(f"{domain.path} is not in the backend catalogue")
            continue
        effective = configuration.effective
        if not _definition_is_active(effective, field.model_dump()):
            errors.append(f"{domain.path} is inactive for the saved configuration")
            continue
        try:
            normalized_domain = normalize_domain(domain, field=field)
            normalized.append(normalized_domain)
            domain_by_path[domain.path] = normalized_domain
        except SearchPlanError as exc:
            errors.append(str(exc))

    if request.execution_mode == "selected_configuration" and request.domains:
        errors.append("selected-configuration mode must submit no search domains")
    if request.execution_mode == "parameter_search" and not request.domains:
        errors.append("parameter-search mode requires at least one search domain")
    if len({domain.path for domain in normalized}) != len(normalized):
        errors.append("search domain paths must be unique")
    raw_count = math.prod(len(domain.values) for domain in normalized) if normalized else 1
    if raw_count > MAX_RAW_COMBINATIONS:
        errors.append(
            f"raw combination count {raw_count} exceeds the {MAX_RAW_COMBINATIONS}-trial admission limit"
        )
    generated_count = 1 if request.execution_mode == "selected_configuration" else min(raw_count, request.trial_budget)
    base_requested = copy.deepcopy(configuration.requested)
    execution_defaults = build_gridlab_studio_configuration()
    trials: list[ResearchSearchTrial] = []
    combinations = itertools.product(*(domain.values for domain in normalized)) if normalized else [()]
    seen_identities: set[str] = set()
    for ordinal, combination in enumerate(itertools.islice(combinations, generated_count)):
        values = copy.deepcopy(base_requested)
        parameters = {
            domain.path: copy.deepcopy(value)
            for domain, value in zip(normalized, combination)
        }
        for path, value in parameters.items():
            _path_set(values, path, copy.deepcopy(value))
        review = _review_for_values(values, project_id=project.id, selection=selection)
        if not review.valid or not review.configuration_identity:
            message = "; ".join(error.message for error in review.errors) or "invalid configuration"
            trials.append(
                ResearchSearchTrial(
                    ordinal=ordinal,
                    parameters=copy.deepcopy(parameters),
                    configuration_identity="invalid",
                    status="INVALID",
                    execution_state="invalid",
                    error=message,
                )
            )
            continue
        identity = review.configuration_identity
        status = "DUPLICATE" if identity in seen_identities else "PENDING"
        seen_identities.add(identity)
        trial = ResearchSearchTrial(
            ordinal=ordinal,
            parameters=copy.deepcopy(parameters),
            configuration_identity=identity,
            status=status,
            execution_state=("duplicate" if status == "DUPLICATE" else "not_attempted"),
        )
        static_feasibility = review_static_grid_feasibility(review.effective)
        static_evidence = (
            ResearchStaticFeasibility.model_validate(static_feasibility.as_payload())
            if static_feasibility.checked
            else None
        )
        if status == "PENDING" and static_feasibility.checked and not static_feasibility.feasible:
            trial = trial.model_copy(
                update={
                    "status": "REJECTED",
                    "execution_state": "rejected",
                    "static_feasibility": static_evidence,
                    "rejection_reasons": list(static_feasibility.reasons),
                }
            )
        elif static_feasibility.checked:
            trial = trial.model_copy(
                update={"static_feasibility": static_evidence}
            )
        try:
            planned_engine_identity = build_gridlab_run_configuration_preview(
                _trial_request_for_identity(
                    project, selection, configuration, trial
                ),
                execution_defaults,
                symbol=selection.symbol,
            ).effective_identity
        except Exception as exc:
            trial = trial.model_copy(
                update={
                    "status": "INVALID",
                    "execution_state": "invalid",
                    "error": f"cannot bind engine execution identity: {exc}",
                }
            )
        else:
            trial = trial.model_copy(
                update={
                    "planned_engine_configuration_identity": planned_engine_identity,
                    "trial_cache_key": trial_cache_key_for(
                        selection=selection,
                        benchmark=benchmark,
                        trial=trial.model_copy(
                            update={
                                "planned_engine_configuration_identity": planned_engine_identity
                            }
                        ),
                    ),
                }
            )
        trials.append(trial)
    if any(trial.status == "INVALID" for trial in trials):
        errors.append("one or more generated combinations fail configuration validation")
    if any(trial.status == "DUPLICATE" for trial in trials):
        errors.append(
            "one or more generated combinations resolve to a duplicate configuration identity"
        )
    rejected_trials = [trial for trial in trials if trial.status == "REJECTED"]
    if rejected_trials and not any(trial.status == "PENDING" for trial in trials):
        errors.append(
            "all generated trials are statically infeasible; adjust the declared "
            "allocation, grid, sizing, venue, or fee assumptions"
        )
    available_bars = 0
    if selection.requested_end <= selection.requested_start:
        errors.append("unavailable_range: selected data range is empty")
    else:
        available_bars = int((selection.requested_end - selection.requested_start).total_seconds() // 60)
        if available_bars <= configuration.review.warmup_bars:
            errors.append(
                f"unavailable_range: selected range has {available_bars} one-minute bars but requires more than "
                f"the {configuration.review.warmup_bars}-bar warm-up"
            )
    if request.execution_mode == "selected_configuration" and trials:
        if trials[0].configuration_identity != configuration.configuration_id:
            errors.append(
                "selected configuration identity does not match the project-bound record"
            )
    benchmark_identity = benchmark.selection_id if benchmark else None
    family_payload = {
        "engine_identity": SEARCH_ENGINE_IDENTITY,
        "build_identity": SEARCH_BUILD_IDENTITY,
        "project": project.id,
        "configuration": configuration.configuration_id,
        "dataset": selection.dataset_identity,
        "range": selection.range_identity,
        "benchmark": benchmark_identity,
        "execution_mode": request.execution_mode,
        "deterministic_policy": SEARCH_DETERMINISTIC_POLICY,
        "domains": [domain.model_dump(exclude_none=True) for domain in normalized],
        "trial_budget": request.trial_budget,
        "trials": [trial.parameters for trial in trials],
    }
    family_identity = content_identity("research-search-family/v1", family_payload)
    fixed = _flatten(configuration.effective)
    for path in domain_by_path:
        fixed.pop(path, None)
    search_parameters = {
        domain.path: domain.values for domain in normalized
    }
    replayable_count = sum(trial.status == "PENDING" for trial in trials)
    total_work = replayable_count * max(available_bars, 1)
    if total_work <= 100_000:
        estimated_work = "small"
    elif total_work <= 5_000_000:
        estimated_work = "moderate"
    else:
        estimated_work = "large"
    planner_warnings = (
        ["Only the first bounded prefix of the deterministic family is evaluated."]
        if raw_count > generated_count
        else []
    )
    if available_bars > 50_000:
        planner_warnings.append(
            "Long replay range may require substantial memory; use a shorter "
            "bounded range for discovery when practical."
        )
    if rejected_trials:
        planner_warnings.append(
            "Statically infeasible trial points are preserved in the family but "
            "consume no replay work."
        )
    preview = ResearchSearchPreview(
        valid=not errors and any(trial.status == "PENDING" for trial in trials),
        project_id=project.id,
        project_revision=project.revision,
        execution_mode=request.execution_mode,
        deterministic_policy=SEARCH_DETERMINISTIC_POLICY,
        engine_identity=SEARCH_ENGINE_IDENTITY,
        build_identity=SEARCH_BUILD_IDENTITY,
        dataset_identity=selection.dataset_identity,
        range_identity=selection.range_identity,
        configuration_identity=configuration.configuration_id,
        benchmark_identity=benchmark_identity,
        family_identity=family_identity,
        effective=configuration.effective,
        fixed_parameters=fixed,
        search_parameters=search_parameters,
        normalized_domains=normalized,
        raw_combination_count=raw_count,
        evaluated_trial_budget=generated_count,
        generated_trial_count=len(trials),
        rejected_trials=len(rejected_trials),
        rejected_trial_reasons={
            reason: sum(reason in trial.rejection_reasons for trial in rejected_trials)
            for reason in sorted(
                {
                    reason
                    for trial in rejected_trials
                    for reason in trial.rejection_reasons
                }
            )
        },
        validation_plan={
            "strict_replay": True,
            "replayable_trial_count": sum(trial.status == "PENDING" for trial in trials),
            "warmup_bars": configuration.review.warmup_bars,
            "fold_design": "single admitted range; no future holdout opened",
            "runtime_estimate_policy": (
                "conservative replayable-trials x max(10 seconds, "
                "ceil(admitted one-minute bars / 100)) baseline"
            ),
        },
        seed=None,
        estimated_work=estimated_work,
        # The canonical engine processes each admitted one-minute bar.  This
        # deliberately conservative estimate scales with the selected range
        # instead of presenting every job as a ten-second run.
        estimated_runtime_seconds=(
            max(10, replayable_count * max(10, math.ceil(available_bars / 100)))
            if replayable_count
            else 0
        ),
        storage_estimate_bytes=replayable_count * max(20_000, available_bars * 256),
        warnings=planner_warnings,
        errors=errors,
    )
    return preview, trials


def build_search_identity(
    preview: ResearchSearchPreview,
    request: ResearchSearchRequest,
) -> ResearchSearchIdentity:
    if not preview.family_identity:
        raise SearchPlanError("cannot identify an invalid search plan")
    # Revision and the reviewed-plan proof are admission metadata, not
    # economic inputs. Excluding them keeps retries/cache lookups stable while
    # the service still validates both at the HTTP boundary.
    request_payload = request.model_dump(
        exclude={"expected_revision", "reviewed_plan_identity", "seed"}
    )
    # The backend-normalised domains, rather than browser spelling, define the
    # request identity.  Equivalent explicit/default units, mappings, or range
    # encodings therefore share one cache identity after admission.
    request_payload["domains"] = [
        domain.model_dump(exclude_none=True)
        for domain in preview.normalized_domains
    ]
    request_identity = content_identity(
        "research-search-request/v1",
        request_payload,
    )
    cache_key = content_identity(
        "research-search-cache/v1",
        {"family": preview.family_identity, "request": request_identity},
    )
    return ResearchSearchIdentity(
        code="research-search/v1",
        engine_identity=preview.engine_identity,
        build_identity=preview.build_identity,
        project=preview.project_id,
        configuration=preview.configuration_identity,
        dataset=preview.dataset_identity,
        range=preview.range_identity,
        benchmark=preview.benchmark_identity,
        family=preview.family_identity,
        request=request_identity,
        cache_key=cache_key,
    )


def _status_job(job: ResearchSearchJob) -> ResearchSearchJob:
    """Return the durable job without embedding immutable replay evidence.

    Search results can be hundreds of megabytes per trial.  Status/list
    endpoints only need lifecycle facts and trial counters; the exact result
    routes load the persisted evidence by job and trial identity when it is
    requested.  Keep the stored model untouched so those routes retain the
    complete evidence payload.
    """
    return job.model_copy(update={
        "trials": [trial.model_copy(update={"result": None}) for trial in job.trials]
    })


def materialize_job(job: ResearchSearchJob) -> ResearchSearchJob:
    job = _status_job(job)
    now = datetime.now(timezone.utc)
    if job.status in {"COMPLETED", "CANCELLED", "FAILED"}:
        elapsed_end = job.completed_at or job.updated_at
        elapsed = (
            max(int((elapsed_end - job.started_at).total_seconds()), 0)
            if job.started_at is not None
            else job.elapsed_seconds
        )
        return job.model_copy(update={
            "elapsed_seconds": elapsed,
            "activity_state": "TERMINAL",
        })
    if job.status == "QUEUED":
        return job.model_copy(update={"activity_state": "QUEUED"})
    if job.status == "RESUMABLE":
        return job.model_copy(update={"activity_state": "RESUMABLE"})

    activity_at = job.last_activity_at or job.updated_at
    elapsed = (
        max(int((now - job.started_at).total_seconds()), 0)
        if job.started_at is not None
        else job.elapsed_seconds
    )
    activity_state = (
        "STALE"
        if (now - activity_at).total_seconds() > SEARCH_HEARTBEAT_STALE_AFTER_SECONDS
        else "SLOW"
        if job.estimated_remaining_seconds is not None
        and job.estimated_remaining_seconds >= 300
        else "ACTIVE"
    )
    return job.model_copy(update={
        "elapsed_seconds": elapsed,
        "last_activity_at": activity_at,
        "activity_state": activity_state,
    })
