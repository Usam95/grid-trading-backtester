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
)
from gridlab.canonical._identity import content_identity
from gridlab._version import __version__ as GRIDLAB_VERSION


MAX_RAW_COMBINATIONS = 10_000
MAX_DOMAIN_VALUES = 256
DEFAULT_SEED = 18_018
SEARCH_ENGINE_IDENTITY = f"gridlab-engine/{GRIDLAB_VERSION}"
SEARCH_BUILD_IDENTITY = f"gridlab-studio-backend/{STUDIO_VERSION}"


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


def normalize_domain(
    domain: ResearchSearchDomain,
    *,
    field: Any,
) -> ResearchSearchDomain:
    """Expand one legal catalogue domain into a canonical sorted value list."""
    if field.fixed or not field.search_eligible:
        raise SearchPlanError(f"{domain.path} is fixed or not search eligible")
    values: list[Any]
    if domain.values:
        if any(value is not None for value in (domain.start, domain.stop, domain.step, domain.resolution)):
            raise SearchPlanError(
                f"{domain.path} cannot combine discrete values with a numeric range"
            )
        values = [_normalise_value(value) for value in domain.values]
    else:
        if domain.start is None or domain.stop is None:
            raise SearchPlanError(
                f"{domain.path} needs values or numeric start and stop"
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
                values = [_normalise_value(start * (ratio**index)) for index in range(count)]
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
    if not values:
        raise SearchPlanError(f"{domain.path} has no values")
    if len(values) > MAX_DOMAIN_VALUES:
        raise SearchPlanError(
            f"{domain.path} exceeds the {MAX_DOMAIN_VALUES}-value domain limit"
        )
    if field.allowed_values:
        invalid = [value for value in values if value not in field.allowed_values]
        if invalid:
            raise SearchPlanError(
                f"{domain.path} contains unsupported values: {', '.join(map(str, invalid))}"
            )
    unique = {_json_sort_key(value) for value in values}
    if len(unique) != len(values):
        raise SearchPlanError(f"{domain.path} contains duplicate values")
    values = sorted(values, key=_value_sort_key)
    return domain.model_copy(
        update={
            "values": values,
            "start": None,
            "stop": None,
            "step": None,
            "resolution": None,
            "unit": domain.unit or field.unit,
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
    trials: list[ResearchSearchTrial] = []
    combinations = itertools.product(*(domain.values for domain in normalized)) if normalized else [()]
    seen_identities: set[str] = set()
    for ordinal, combination in enumerate(itertools.islice(combinations, generated_count)):
        values = copy.deepcopy(base_requested)
        parameters = {
            domain.path: value for domain, value in zip(normalized, combination)
        }
        for path, value in parameters.items():
            _path_set(values, path, value)
        review = _review_for_values(values, project_id=project.id, selection=selection)
        if not review.valid or not review.configuration_identity:
            message = "; ".join(error.message for error in review.errors) or "invalid configuration"
            trials.append(ResearchSearchTrial(
                ordinal=ordinal,
                parameters=parameters,
                configuration_identity="invalid",
                status="INVALID",
                error=message,
            ))
            continue
        identity = review.configuration_identity
        status = "DUPLICATE" if identity in seen_identities else "PENDING"
        seen_identities.add(identity)
        trials.append(ResearchSearchTrial(
            ordinal=ordinal,
            parameters=parameters,
            configuration_identity=identity,
            status=status,
        ))
    if any(trial.status == "INVALID" for trial in trials):
        errors.append("one or more generated combinations fail configuration validation")
    if any(trial.status == "DUPLICATE" for trial in trials):
        errors.append(
            "one or more generated combinations resolve to a duplicate configuration identity"
        )
    available_bars = 0
    if selection.requested_end <= selection.requested_start:
        errors.append("selected data range is empty")
    else:
        available_bars = int((selection.requested_end - selection.requested_start).total_seconds() // 60)
        if available_bars <= configuration.review.warmup_bars:
            errors.append(
                f"selected range has {available_bars} one-minute bars but requires more than "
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
        "domains": [domain.model_dump(exclude_none=True) for domain in normalized],
        "trial_budget": request.trial_budget,
        "seed": request.seed,
        "trials": [trial.parameters for trial in trials],
    }
    family_identity = content_identity("research-search-family/v1", family_payload)
    fixed = _flatten(configuration.effective)
    for path in domain_by_path:
        fixed.pop(path, None)
    search_parameters = {
        domain.path: domain.values for domain in normalized
    }
    total_work = generated_count * max(available_bars, 1)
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
    preview = ResearchSearchPreview(
        valid=not errors and all(trial.status == "PENDING" for trial in trials),
        project_id=project.id,
        project_revision=project.revision,
        execution_mode=request.execution_mode,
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
        validation_plan={
            "strict_replay": True,
            "warmup_bars": configuration.review.warmup_bars,
            "fold_design": "single admitted range; no future holdout opened",
        },
        seed=request.seed,
        estimated_work=estimated_work,
        # The canonical engine processes each admitted one-minute bar.  This
        # deliberately conservative estimate scales with the selected range
        # instead of presenting every job as a ten-second run.
        estimated_runtime_seconds=max(10, generated_count * max(10, math.ceil(available_bars / 100))),
        storage_estimate_bytes=generated_count * max(20_000, available_bars * 256),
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
    request_identity = content_identity(
        "research-search-request/v1",
        request.model_dump(exclude={"expected_revision", "reviewed_plan_identity"}),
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


def materialize_job(job: ResearchSearchJob) -> ResearchSearchJob:
    if job.started_at is None or job.status in {"COMPLETED", "CANCELLED", "FAILED"}:
        return job
    return job.model_copy(update={
        "elapsed_seconds": max(
            int((datetime.now(timezone.utc) - job.started_at).total_seconds()), 0
        )
    })
