"""Backend-owned planning primitives for Research Studio V2 Ticket 56.

This module deliberately contains no browser policy and no optimizer. It turns
the saved regime-aware configuration plus typed domains into a deterministic,
bounded staged trial family. Execution is supplied by the application worker
so the same canonical Grid Lab evidence path is used for both execution modes.
"""

from __future__ import annotations

import copy
import itertools
import json
import math
import re
from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation
from typing import Any, Literal, cast

from backend.research_configurations import (
    _definition_is_active,
    _identity as configuration_identity,
    _path_set,
    build_catalogue,
    build_review,
)
from backend.gridlab_runs import (
    GRIDLAB_RUN_EVIDENCE_SCHEMA_VERSION,
    build_gridlab_execution_provenance,
    build_gridlab_run_configuration_preview,
    build_gridlab_studio_configuration,
)
from backend.research_cache import trial_cache_identity
from backend import __version__ as STUDIO_VERSION
from backend.schemas import (
    ResearchApiErrorDetail,
    ResearchBenchmarkSelection,
    GridLabRunRequest,
    GridLabRunSubmissionSpec,
    ResearchConfigurationPreviewRequest,
    ResearchConfigurationRecord,
    ResearchDataSelection,
    ResearchProject,
    ResearchSearchDomain,
    ResearchBuildProvenance,
    ResearchSearchIdentity,
    ResearchSearchJob,
    ResearchSearchPreview,
    ResearchExecutionMode,
    ResearchSearchRequest,
    ResearchSearchStage,
    ResearchSearchEvidenceLevel,
    ResearchSearchTrial,
    ResearchStaticFeasibility,
)
from backend.research_error_catalog import research_api_error_detail
from backend.research_static_feasibility import review_static_grid_feasibility
from backend.research_capacity import (
    MAX_SUPPORTED_SELECTED_REPLAY_BARS,
    TICKET118_DEVELOPMENT_END,
    TICKET118_DEVELOPMENT_START,
    capacity_admission_for_plan,
    capacity_calibration_for_plan,
    load_selected_capacity_receipt,
    selected_configuration_capacity_scope,
    ticket118_development_range,
)
from backend.research_admissibility import evaluate_search_trial_admissibility
from backend.research_identity import build_research_build_provenance

from gridlab.canonical._identity import content_identity
from gridlab._version import __version__ as GRIDLAB_VERSION


SEARCH_HEARTBEAT_STALE_AFTER_SECONDS = 60
MAX_RAW_COMBINATIONS = 10_000
MAX_DOMAIN_VALUES = 256
DEFAULT_SEED = 18_018
SEARCH_ENGINE_IDENTITY = f"gridlab-engine/{GRIDLAB_VERSION}"
SEARCH_BUILD_IDENTITY = f"gridlab-studio-backend/{STUDIO_VERSION}"
SEARCH_DETERMINISTIC_POLICY = "deterministic_staged_search/v1"
SEARCH_POLICY_VERSION = "deterministic-staged-search/v2"
SEARCH_SELECTION_METRIC = "median_quarterly_return"
SEARCH_SELECTION_METRIC_IDENTITY = "median_quarterly_return/v1"
MAX_SEARCH_DIMENSIONS = 5
MAX_PLATEAU_SEEDS = 4
MAX_LOCAL_NEIGHBORHOOD_SIZE = 51
MAX_FINALISTS = 8
MIN_PLATEAU_SUCCESSFUL_NEIGHBORS = 24
PLATEAU_SUCCESS_RATE = Decimal("0.60")
PLATEAU_RETURN_TOLERANCE = Decimal("0.0025")

_STAGE_ORDER = (
    "STATIC_ADMISSION",
    "BROAD_EXPLORATION",
    "NEIGHBORHOOD_SELECTION",
    "LOCAL_REFINEMENT",
    "FINALIST_REPLAY",
)
_SOBOL_PARAMETERS = (
    (1, 0, (1,)),
    (2, 1, (1, 3)),
    (3, 1, (1, 3, 1)),
    (3, 2, (1, 1, 1)),
    (4, 1, (1, 3, 5, 13)),
)


def trial_cache_key_for(
    *,
    selection: ResearchDataSelection,
    benchmark: ResearchBenchmarkSelection | None,
    trial: ResearchSearchTrial,
) -> str | None:
    """Build the exact reusable-trial identity after engine admission."""
    if (
        trial.configuration_identity == "invalid"
        or not trial.planned_engine_configuration_identity
    ):
        return None
    return trial_cache_identity(
        dataset_identity=selection.dataset_identity,
        range_identity=selection.range_identity,
        benchmark_identity=benchmark.selection_id if benchmark else None,
        configuration_identity=trial.configuration_identity,
        engine_configuration_identity=trial.planned_engine_configuration_identity,
        engine_identity=SEARCH_ENGINE_IDENTITY,
        build_identity=trial.planned_build_identity or SEARCH_BUILD_IDENTITY,
        evidence_schema_identity=GRIDLAB_RUN_EVIDENCE_SCHEMA_VERSION,
        execution_identity=trial.planned_execution_identity,
        evidence_stage_identity=trial.evidence_stage_identity,
    )


def finalist_replay_identity(family_identity: str, trial: ResearchSearchTrial) -> str:
    """Identify a finalist replay independently from discovery evidence."""
    return content_identity(
        "research-search-finalist-replay/v1",
        {
            "family_identity": family_identity,
            "source_ordinal": trial.ordinal,
            "configuration_identity": trial.configuration_identity,
            "planned_engine_configuration_identity": trial.planned_engine_configuration_identity,
        },
    )


class SearchPlanError(ValueError):
    """A precise, pre-execution search admission failure."""


def _sobol_directions(dimension: int) -> tuple[int, ...]:
    """Return 32-bit direction numbers for one small deterministic Sobol net."""
    if dimension < 0 or dimension >= len(_SOBOL_PARAMETERS):
        raise SearchPlanError(
            f"staged search supports at most {MAX_SEARCH_DIMENSIONS} parameters"
        )
    if dimension == 0:
        return tuple(1 << (32 - index) for index in range(1, 33))
    degree, polynomial, initial = _SOBOL_PARAMETERS[dimension]
    values = [0] * 33
    for index, value in enumerate(initial, start=1):
        values[index] = value << (32 - index)
    for index in range(degree + 1, 33):
        value = values[index - degree] ^ (values[index - degree] >> degree)
        for bit in range(1, degree):
            if (polynomial >> (degree - 1 - bit)) & 1:
                value ^= values[index - bit]
        values[index] = value & 0xFFFFFFFF
    return tuple(values[1:])


def generate_scrambled_sobol_points(
    dimension_count: int, budget: int, seed: int
) -> list[tuple[float, ...]]:
    """Generate a reproducible digitally scrambled Sobol family.

    A fixed-width integer implementation avoids platform float and worker
    differences.  The seed is a digital shift, so it changes the family while
    retaining the space-filling net and never consults a result metric.
    """
    if dimension_count < 1 or dimension_count > MAX_SEARCH_DIMENSIONS:
        raise SearchPlanError(
            f"staged search requires one to {MAX_SEARCH_DIMENSIONS} dimensions"
        )
    if budget < 1:
        return []
    directions = [_sobol_directions(dimension) for dimension in range(dimension_count)]
    shifts = [
        int(
            content_identity(
                "research-search-scramble/v1",
                {"seed": seed, "dimension": dimension},
            ).split(":", 1)[-1][:8],
            16,
        )
        for dimension in range(dimension_count)
    ]
    points: list[tuple[float, ...]] = []
    state = [0] * dimension_count
    for index in range(budget):
        gray = index ^ (index >> 1)
        if index:
            previous_gray = (index - 1) ^ ((index - 1) >> 1)
            changed_bit = (gray ^ previous_gray).bit_length() - 1
            for dimension in range(dimension_count):
                state[dimension] ^= directions[dimension][changed_bit]
        points.append(
            tuple(
                ((state[dimension] ^ shifts[dimension]) & 0xFFFFFFFF) / 2**32
                for dimension in range(dimension_count)
            )
        )
    return points


def _metric_sources(trial: ResearchSearchTrial) -> tuple[dict[str, Any], ...]:
    result = trial.result_summary
    if not isinstance(result, dict):
        return ()
    # Canonical compact artifacts retain engine metrics under ``engine``;
    # synthetic planner tests and older embedded results may expose them at
    # the top level. Keep both representations equivalent while never
    # consulting holdout/future sections.
    engine = result.get("engine")
    engine_metrics = engine.get("metrics") if isinstance(engine, dict) else None
    metrics = result.get("metrics")
    return tuple(
        candidate
        for candidate in (metrics, engine_metrics, result)
        if isinstance(candidate, dict)
    )


def drawdown_policy_identity(trial: ResearchSearchTrial) -> str | None:
    for candidate in _metric_sources(trial):
        value = candidate.get("drawdown_policy_identity")
        if isinstance(value, str) and value:
            return value
    return None


def has_required_drawdown_policy(trial: ResearchSearchTrial) -> bool:
    summary = trial.result_summary or {}
    return (
        summary.get("schema_version") != GRIDLAB_RUN_EVIDENCE_SCHEMA_VERSION
        or drawdown_policy_identity(trial) is not None
    )


def _metric_value(trial: ResearchSearchTrial, *keys: str) -> Decimal | None:
    candidates = _metric_sources(trial)
    for key in keys:
        for candidate in candidates:
            value = candidate.get(key)
            if value is not None:
                try:
                    return _number(value, field=f"metric {key}")
                except SearchPlanError:
                    return None
    return None


def _hard_gate_passes(trial: ResearchSearchTrial) -> bool:
    return evaluate_search_trial_admissibility(trial).ranking_admissible


def _hard_gate_state(trial: ResearchSearchTrial) -> str:
    """Return only an explicit gate decision; missing evidence stays unevaluated."""
    return evaluate_search_trial_admissibility(trial).hard_gate_state


def decorate_staged_evidence(
    trial: ResearchSearchTrial, result: dict[str, Any]
) -> dict[str, Any]:
    """Attach an auditable identity to finalist evidence without mutating input."""
    if not trial.evidence_stage_identity:
        return result
    decorated = copy.deepcopy(result)
    decorated["staged_search"] = {
        "stage": trial.stage,
        "evidence_level": trial.evidence_level,
        "evidence_stage_identity": trial.evidence_stage_identity,
        "replayed_from_ordinal": trial.finalist_source_ordinal,
    }
    return decorated


def evaluate_hard_gates(result: dict[str, Any]) -> dict[str, Any]:
    """Materialize an explicit development-evidence gate decision."""
    gate_payload_present = "hard_gates" in result or "gates" in result
    existing = result.get("hard_gates", result.get("gates"))
    if isinstance(existing, dict) and "all_passed" in existing:
        return result
    provenance = result.get("provenance")
    computed = isinstance(provenance, dict) and provenance.get("computed") is True
    unverified = isinstance(provenance, dict) and not provenance.get(
        "unverified_sections"
    )
    evaluated = (
        not gate_payload_present
        and computed
        and unverified
        and all(
            isinstance(result.get(key), dict)
            for key in ("submitted_configuration", "dataset", "engine")
        )
    )
    gated = copy.deepcopy(result)
    gated["hard_gates"] = {
        "all_passed": evaluated,
        "provenance_computed": computed,
        "unverified_sections_empty": unverified,
        "required_evidence_sections_present": evaluated,
    }
    return gated


def rank_search_trials(trials: list[ResearchSearchTrial]) -> list[ResearchSearchTrial]:
    """Rank only completed, hard-gated development outcomes.

    The comparison deliberately uses a lexicographic policy after admission;
    no scalar objective or holdout metric is available to the planner.
    """
    eligible = [
        trial
        for trial in trials
        if _hard_gate_passes(trial)
        and _metric_value(trial, SEARCH_SELECTION_METRIC) is not None
        and has_required_drawdown_policy(trial)
    ]
    if len({drawdown_policy_identity(trial) for trial in eligible}) > 1:
        return []

    def key(trial: ResearchSearchTrial) -> tuple[Any, ...]:
        median_return = _metric_value(trial, SEARCH_SELECTION_METRIC)
        drawdown = _metric_value(trial, "max_drawdown")
        worst_return = _metric_value(trial, "worst_quarterly_return")
        orders = _metric_value(trial, "max_concurrent_effective_orders")
        turnover = _metric_value(trial, "turnover")
        return (
            -(median_return if median_return is not None else Decimal("-Infinity")),
            abs(drawdown) if drawdown is not None else Decimal("Infinity"),
            -(worst_return if worst_return is not None else Decimal("-Infinity")),
            orders if orders is not None else Decimal("Infinity"),
            turnover if turnover is not None else Decimal("Infinity"),
            trial.configuration_identity,
        )

    return sorted(eligible, key=key)


def _domain_numeric_step(domain: ResearchSearchDomain) -> Decimal | None:
    values = [
        value
        for value in domain.values
        if isinstance(value, (int, float)) and not isinstance(value, bool)
    ]
    if not values:
        return None
    decimals = sorted(_number(value, field=domain.path) for value in values)
    if len(decimals) == 1:
        return (
            Decimal("1")
            if decimals[0] == decimals[0].to_integral_value()
            else abs(decimals[0]) * Decimal("0.1")
        )
    return min(
        (right - left for left, right in zip(decimals, decimals[1:]) if right > left),
        default=Decimal("1"),
    )


def _nearest_domain_value(domain: ResearchSearchDomain, value: Decimal) -> Any:
    numeric_values = [
        item
        for item in domain.values
        if isinstance(item, (int, float)) and not isinstance(item, bool)
    ]
    if not numeric_values:
        return None
    if all(
        isinstance(item, int) and not isinstance(item, bool) for item in numeric_values
    ):
        candidate: int | float = int(value.to_integral_value(rounding="ROUND_HALF_UP"))
    else:
        candidate = float(value)
    lower = min(numeric_values)
    upper = max(numeric_values)
    candidate = min(max(candidate, lower), upper)
    if candidate in domain.values:
        return candidate
    return min(
        domain.values, key=lambda item: abs(_number(item, field=domain.path) - value)
    )


def _perturb_domain_value(
    domain: ResearchSearchDomain, value: Any, direction: int
) -> Any:
    if not isinstance(value, (int, float)) or isinstance(value, bool):
        return value
    step = _domain_numeric_step(domain) or Decimal("1")
    # Integer rung dimensions use the declared one-rung move; continuous
    # dimensions use a bounded ten-percent move, matching the validation spec.
    if all(
        isinstance(item, int) and not isinstance(item, bool) for item in domain.values
    ):
        delta = max(Decimal("1"), step) * Decimal(direction)
    else:
        delta = max(
            abs(_number(value, field=domain.path)) * Decimal("0.10"), step
        ) * Decimal(direction)
    return _nearest_domain_value(domain, _number(value, field=domain.path) + delta)


def build_local_refinement_parameters(
    center: ResearchSearchTrial, domains: list[ResearchSearchDomain]
) -> list[dict[str, Any]]:
    """Build the center's deterministic 1 + 2d + 4*C(d,2) neighborhood."""
    ordered = sorted(domains, key=lambda domain: domain.path)
    center_parameters = dict(center.parameters)
    candidates: list[dict[str, Any]] = []

    def add(changes: dict[str, Any]) -> None:
        parameters = dict(center_parameters)
        parameters.update(changes)
        if parameters != center_parameters and parameters not in candidates:
            candidates.append(parameters)

    for domain in ordered:
        current = center_parameters.get(domain.path)
        if current is None:
            continue
        for direction in (-1, 1):
            add({domain.path: _perturb_domain_value(domain, current, direction)})
    for index, left in enumerate(ordered):
        for right in ordered[index + 1 :]:
            left_value = center_parameters.get(left.path)
            right_value = center_parameters.get(right.path)
            if left_value is None or right_value is None:
                continue
            for left_direction in (-1, 1):
                for right_direction in (-1, 1):
                    add(
                        {
                            left.path: _perturb_domain_value(
                                left, left_value, left_direction
                            ),
                            right.path: _perturb_domain_value(
                                right, right_value, right_direction
                            ),
                        }
                    )
    return candidates[:MAX_LOCAL_NEIGHBORHOOD_SIZE]


def assess_finalist_stage_reachability(
    execution_mode: ResearchExecutionMode,
    trials: list[ResearchSearchTrial],
    domains: list[ResearchSearchDomain],
    stage_budgets: dict[str, int],
) -> tuple[bool, list[str]]:
    """Assess structural finalist-stage reachability without predicting outcomes.

    A reachable plan has a declared neighborhood-selection slot, enough local
    budget to evaluate one complete neighborhood that meets the plateau's
    structural requirements, and at least one finalist replay slot. Passing
    these checks does not imply that any trial will pass its development gates.
    """
    if execution_mode == "selected_configuration":
        return False, [
            "Selected-configuration runs execute one saved configuration and are exploratory only."
        ]
    if not domains:
        return False, [
            "Parameter search requires declared dimensions before it can reach finalist evidence."
        ]

    missing_stages = [
        name
        for name in ("neighborhood_selection", "finalist_replay")
        if stage_budgets.get(name, 0) <= 0
    ]
    if missing_stages:
        return False, [
            "The plan must allocate work to "
            + " and ".join(missing_stages)
            + " before it can reach finalist evidence."
        ]

    local_budget = stage_budgets.get("local_refinement", 0)
    if local_budget <= 0:
        return False, [
            "The plan has no local-refinement budget for a complete qualifying neighborhood."
        ]

    pending_centers = [trial for trial in trials if trial.status == "PENDING"]
    if not pending_centers:
        return False, [
            "The plan has no pending broad trial that could seed neighborhood selection."
        ]

    qualifying_neighborhood_sizes: list[int] = []
    for center in pending_centers:
        neighborhood = build_local_refinement_parameters(center, domains)
        if len(neighborhood) < MIN_PLATEAU_SUCCESSFUL_NEIGHBORS:
            continue
        dimension_support: set[str] = set()
        for parameters in neighborhood:
            changed = [
                domain.path
                for domain in domains
                if parameters.get(domain.path) != center.parameters.get(domain.path)
            ]
            if len(changed) == 1:
                dimension_support.add(changed[0])
        if all(domain.path in dimension_support for domain in domains):
            qualifying_neighborhood_sizes.append(len(neighborhood))

    if not qualifying_neighborhood_sizes:
        return False, [
            "No pending broad trial can form 24 distinct neighbors with one-dimensional support for every search dimension."
        ]

    minimum_complete_neighborhood = min(qualifying_neighborhood_sizes)
    if local_budget < minimum_complete_neighborhood:
        return False, [
            "The local-refinement budget is "
            f"{local_budget}; a complete qualifying neighborhood needs "
            f"{minimum_complete_neighborhood} trials."
        ]
    return True, []


def _parameter_distance(
    left: ResearchSearchTrial,
    right: ResearchSearchTrial,
    domains: list[ResearchSearchDomain],
) -> Decimal:
    distance = Decimal("0")
    for domain in domains:
        left_value = left.parameters.get(domain.path)
        right_value = right.parameters.get(domain.path)
        if left_value == right_value:
            continue
        if isinstance(left_value, (int, float)) and isinstance(
            right_value, (int, float)
        ):
            width = max(
                _number(max(domain.values), field=domain.path)
                - _number(min(domain.values), field=domain.path),
                Decimal("1"),
            )
            distance += (
                abs(
                    _number(left_value, field=domain.path)
                    - _number(right_value, field=domain.path)
                )
                / width
            )
        else:
            distance += Decimal("1")
    return distance


def select_distinct_neighborhoods(
    trials: list[ResearchSearchTrial],
    domains: list[ResearchSearchDomain],
    *,
    max_seeds: int = MAX_PLATEAU_SEEDS,
) -> list[dict[str, Any]]:
    """Choose distinct high-ranking development seeds and record each decision."""
    ranked = rank_search_trials(trials)
    if not ranked:
        return [
            {"entered": False, "reason": "no complete hard-gated training evidence"}
        ]
    selected: list[ResearchSearchTrial] = []
    decisions: list[dict[str, Any]] = []
    for candidate in ranked:
        if len(selected) >= max_seeds:
            break
        if any(
            _parameter_distance(candidate, existing, domains) < Decimal("0.20")
            for existing in selected
        ):
            decisions.append(
                {
                    "entered": False,
                    "seed_ordinal": candidate.ordinal,
                    "seed_identity": candidate.configuration_identity,
                    "reason": "neighborhood overlaps a higher-ranked seed",
                }
            )
            continue
        selected.append(candidate)
        neighborhood_id = content_identity(
            "research-search-neighborhood/v1",
            {
                "seed": candidate.configuration_identity,
                "parameters": candidate.parameters,
                "domains": [
                    domain.model_dump(exclude_none=True)
                    for domain in sorted(domains, key=lambda item: item.path)
                ],
            },
        )
        decisions.append(
            {
                "entered": True,
                "seed_ordinal": candidate.ordinal,
                "seed_identity": candidate.configuration_identity,
                "neighborhood_id": neighborhood_id,
                "rank": len(selected),
                "reason": "distinct hard-gated development seed",
            }
        )
    return decisions


def evaluate_search_plateau(
    center: ResearchSearchTrial,
    trials: list[ResearchSearchTrial],
    neighborhood_parameters: list[dict[str, Any]],
    domains: list[ResearchSearchDomain],
) -> dict[str, Any]:
    """Return an auditable, training-only plateau decision for one seed."""
    center_return = _metric_value(center, SEARCH_SELECTION_METRIC)
    admitted = 0
    successful = 0
    evaluated = 0
    disqualified = 0
    missing_selection_metric = 0
    dimension_support = {domain.path: 0 for domain in domains}
    parameter_keys = {
        json.dumps(parameters, sort_keys=True, default=str)
        for parameters in neighborhood_parameters
    }
    for trial in trials:
        key = json.dumps(trial.parameters, sort_keys=True, default=str)
        if key not in parameter_keys or trial.parameters == center.parameters:
            continue
        evaluated += 1
        if not _hard_gate_passes(trial):
            disqualified += 1
            continue
        admitted += 1
        trial_return = _metric_value(trial, SEARCH_SELECTION_METRIC)
        if center_return is None or trial_return is None:
            missing_selection_metric += 1
            disqualified += 1
            continue
        if abs(trial_return - center_return) <= PLATEAU_RETURN_TOLERANCE:
            successful += 1
            changed = [
                domain.path
                for domain in domains
                if trial.parameters.get(domain.path)
                != center.parameters.get(domain.path)
            ]
            if len(changed) == 1:
                dimension_support[changed[0]] += 1
    rate = Decimal(successful) / Decimal(evaluated) if evaluated else Decimal("0")
    qualified = (
        _hard_gate_passes(center)
        and successful >= MIN_PLATEAU_SUCCESSFUL_NEIGHBORS
        and evaluated == len(parameter_keys)
        and disqualified == 0
        and rate >= PLATEAU_SUCCESS_RATE
        and all(value > 0 for value in dimension_support.values())
    )
    if center_return is None:
        reason = (
            "plateau seed is missing the required selection metric "
            f"{SEARCH_SELECTION_METRIC}"
        )
    elif missing_selection_metric:
        reason = (
            f"{missing_selection_metric} plateau neighbors are missing the required "
            f"selection metric {SEARCH_SELECTION_METRIC}"
        )
    elif qualified:
        reason = "qualified hard-gated training plateau"
    else:
        reason = (
            f"plateau requires {MIN_PLATEAU_SUCCESSFUL_NEIGHBORS} successful neighbors; "
            f"got {successful} of {admitted}"
        )
    return {
        "qualified": qualified,
        "selection_metric_identity": SEARCH_SELECTION_METRIC_IDENTITY,
        "successful_neighbors": successful,
        "admitted_neighbors": admitted,
        "evaluated_neighbors": evaluated,
        "disqualified_neighbors": disqualified,
        "success_rate": str(rate),
        "dimension_support": dimension_support,
        "reason": reason,
    }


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


def _field_capabilities(
    field: Any,
) -> tuple[str, list[str], list[str], list[str], list[str], bool]:
    """Read the complete backend-declared search contract for one field."""
    fields_set: set[str] = getattr(field, "model_fields_set", set())
    value_type = getattr(field, "value_type", "number")
    if "value_type" not in fields_set:
        if field.allowed_values and all(
            isinstance(value, bool) for value in field.allowed_values
        ):
            value_type = "boolean"
        elif field.allowed_values:
            value_type = "enum"
        elif field.unit in {"levels", "bars", "steps", "orders"}:
            value_type = "integer"
    units = list(getattr(field, "supported_units", None) or [field.unit])
    scales = list(getattr(field, "supported_scales", None) or ["linear"])
    resolutions = list(getattr(field, "supported_resolutions", None) or ["values"])
    mappings = list(getattr(field, "supported_mappings", None) or ["identity"])
    if "supported_resolutions" not in fields_set and value_type in {
        "integer",
        "number",
    }:
        resolutions = ["values", "step", "count"]
    if "supported_scales" not in fields_set and value_type == "number":
        scales = ["linear", "log"]
    nullable = bool(getattr(field, "nullable", False))
    return value_type, units, scales, resolutions, mappings, nullable


def _legal_numeric_bounds(
    field: Any,
) -> tuple[Decimal | None, Decimal | None, bool, bool]:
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
            raise SearchPlanError(f"{domain.path} requires non-empty action-set values")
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
            value = [action for action in field.allowed_values if action in actions]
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
    (
        value_type,
        supported_units,
        supported_scales,
        supported_resolutions,
        supported_mappings,
        nullable,
    ) = _field_capabilities(field)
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
        if any(
            value is not None
            for value in (domain.start, domain.stop, domain.step, domain.resolution)
        ):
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
                values = [
                    _normalise_value(start + increment * index)
                    for index in range(count)
                ]
        else:
            step = _number(
                domain.step if domain.step is not None else 1,
                field=f"{domain.path}.step",
            )
            if step <= 0 or stop < start:
                raise SearchPlanError(
                    f"{domain.path} requires stop >= start and step > 0"
                )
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
        },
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
    return configuration_identity(effective, project_id=project.id, selection=selection)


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
        base_asset=selection.base_asset,
        quote_asset=selection.quote_asset,
    ).effective_identity


def _compact_outcome(trial: ResearchSearchTrial) -> dict[str, Any]:
    """Build the result-free immutable ledger entry for every trial state."""
    return {
        "ordinal": trial.ordinal,
        "stage": trial.stage,
        "evidence_level": trial.evidence_level,
        "status": trial.status,
        "execution_state": trial.execution_state,
        "configuration_identity": trial.configuration_identity,
        "planned_engine_configuration_identity": trial.planned_engine_configuration_identity,
        "planned_build_identity": trial.planned_build_identity,
        "planned_execution_identity": trial.planned_execution_identity,
        "execution_identity": trial.execution_identity,
        "hard_gate_state": trial.hard_gate_state,
        "ranking_eligible": trial.ranking_eligible,
        "finalist": trial.finalist,
        "evidence_stage_identity": trial.evidence_stage_identity,
        "finalist_source_ordinal": trial.finalist_source_ordinal,
        "reason": (
            trial.error
            or trial.neighborhood_decision
            or "; ".join(trial.rejection_reasons)
            or (
                "duplicate configuration identity"
                if trial.status == "DUPLICATE"
                else None
            )
        ),
        "result_id": trial.result_id,
        "artifact_id": trial.artifact_id,
    }


def _build_plan_provenance(
    selection: ResearchDataSelection,
    configuration: ResearchConfigurationRecord,
    execution_defaults: Any,
) -> ResearchBuildProvenance:
    request = GridLabRunRequest(
        dataset_identity=selection.dataset_identity,
        range_identity=selection.range_identity,
        start=selection.requested_start,
        end=selection.requested_end,
        strict_replay=True,
        spec=GridLabRunSubmissionSpec.model_validate(configuration.effective),
    )
    execution = build_gridlab_execution_provenance(
        request,
        execution_defaults,
        symbol=selection.symbol,
        base_asset=selection.base_asset,
        quote_asset=selection.quote_asset,
    )
    return ResearchBuildProvenance.model_validate(
        build_research_build_provenance(
            evidence_schema_identity=GRIDLAB_RUN_EVIDENCE_SCHEMA_VERSION,
            execution_provenance=execution,
            engine_identity=SEARCH_ENGINE_IDENTITY,
            base_build_identity=SEARCH_BUILD_IDENTITY,
        ).as_dict()
    )


def _trial_for_parameters(
    *,
    ordinal: int,
    parameters: dict[str, Any],
    stage: ResearchSearchStage,
    evidence_level: ResearchSearchEvidenceLevel,
    project: ResearchProject,
    selection: ResearchDataSelection,
    configuration: ResearchConfigurationRecord,
    benchmark: ResearchBenchmarkSelection | None,
    execution_defaults: Any,
    build_provenance: ResearchBuildProvenance,
    seen_identities: set[str],
    neighborhood_id: str | None = None,
    neighborhood_decision: str | None = None,
) -> ResearchSearchTrial:
    values = copy.deepcopy(configuration.requested)
    for path, value in parameters.items():
        _path_set(values, path, copy.deepcopy(value))
    review = _review_for_values(values, project_id=project.id, selection=selection)
    if not review.valid or not review.configuration_identity:
        trial = ResearchSearchTrial(
            ordinal=ordinal,
            parameters=copy.deepcopy(parameters),
            configuration_identity="invalid",
            status="INVALID",
            execution_state="invalid",
            stage=stage,
            evidence_level=evidence_level,
            neighborhood_id=neighborhood_id,
            neighborhood_decision=neighborhood_decision,
            error=(
                "; ".join(error.message for error in review.errors)
                or "invalid configuration"
            ),
        )
        return trial.model_copy(update={"compact_outcome": _compact_outcome(trial)})
    identity = review.configuration_identity
    status: Literal["DUPLICATE", "PENDING"] = (
        "DUPLICATE" if identity in seen_identities else "PENDING"
    )
    seen_identities.add(identity)
    trial = ResearchSearchTrial(
        ordinal=ordinal,
        parameters=copy.deepcopy(parameters),
        configuration_identity=identity,
        status=status,
        execution_state=("duplicate" if status == "DUPLICATE" else "not_attempted"),
        stage=stage,
        evidence_level=evidence_level,
        neighborhood_id=neighborhood_id,
        neighborhood_decision=neighborhood_decision,
    )
    static_feasibility = review_static_grid_feasibility(
        review.effective,
        activation_price=getattr(selection, "activation_price", None),
    )
    if static_feasibility.checked:
        static_evidence = ResearchStaticFeasibility.model_validate(
            static_feasibility.as_payload()
        )
        trial = trial.model_copy(update={"static_feasibility": static_evidence})
        if status == "PENDING" and not static_feasibility.feasible:
            trial = trial.model_copy(
                update={
                    "status": "REJECTED",
                    "execution_state": "rejected",
                    "rejection_reasons": list(static_feasibility.reasons),
                }
            )
    try:
        planned_engine_identity = build_gridlab_run_configuration_preview(
            _trial_request_for_identity(project, selection, configuration, trial),
            execution_defaults,
            symbol=selection.symbol,
            base_asset=selection.base_asset,
            quote_asset=selection.quote_asset,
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
                "planned_build_identity": build_provenance.build_identity,
                "planned_execution_identity": build_provenance.execution_identity,
            }
        )
        trial = trial.model_copy(
            update={
                "trial_cache_key": trial_cache_key_for(
                    selection=selection,
                    benchmark=benchmark,
                    trial=trial,
                ),
            }
        )
    return trial.model_copy(update={"compact_outcome": _compact_outcome(trial)})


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
    elif (
        selection.role != "strict_replay"
        or selection.strict_replay_readiness != "ready"
    ):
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
    normalized.sort(key=lambda domain: domain.path)
    if (
        request.execution_mode == "parameter_search"
        and len(normalized) > MAX_SEARCH_DIMENSIONS
    ):
        errors.append(
            f"staged search supports at most {MAX_SEARCH_DIMENSIONS} searchable dimensions"
        )
    raw_count = (
        math.prod(len(domain.values) for domain in normalized) if normalized else 1
    )
    if raw_count > MAX_RAW_COMBINATIONS:
        errors.append(
            f"raw combination count {raw_count} exceeds the {MAX_RAW_COMBINATIONS}-trial admission limit"
        )
    generated_count = (
        1
        if request.execution_mode == "selected_configuration"
        else min(raw_count, request.trial_budget)
    )
    execution_defaults = build_gridlab_studio_configuration()
    build_provenance = _build_plan_provenance(
        selection, configuration, execution_defaults
    )
    trials: list[ResearchSearchTrial] = []
    seen_identities: set[str] = set()
    seed = DEFAULT_SEED if request.seed is None else request.seed
    if request.execution_mode == "selected_configuration":
        parameters_by_ordinal: list[dict[str, Any]] = [{}]
    elif raw_count <= generated_count:
        # Exhaustive enumeration is appropriate only when the complete legal
        # domain fits the declared broad budget.  It is not a prefix.
        parameters_by_ordinal = [
            {
                domain.path: copy.deepcopy(value)
                for domain, value in zip(normalized, combination)
            }
            for combination in itertools.product(
                *(domain.values for domain in normalized)
            )
        ]
    else:
        # Digital nets can collide after mapping onto small categorical cells.
        # Advance through the same deterministic sequence until the declared
        # broad budget is filled; if the legal domain is exhausted, retain the
        # duplicate outcome rather than silently replacing it.
        point_budget = max(generated_count * 8, generated_count)
        points = generate_scrambled_sobol_points(len(normalized), point_budget, seed)
        parameters_by_ordinal = []
        unique_parameters: set[str] = set()
        duplicate_parameters: list[dict[str, Any]] = []
        for point in points:
            parameters = {
                domain.path: copy.deepcopy(
                    domain.values[
                        min(
                            int(point[dimension] * len(domain.values)),
                            len(domain.values) - 1,
                        )
                    ]
                )
                for dimension, domain in enumerate(normalized)
            }
            parameter_key = _json_sort_key(parameters)
            if parameter_key in unique_parameters:
                duplicate_parameters.append(parameters)
                continue
            unique_parameters.add(parameter_key)
            parameters_by_ordinal.append(parameters)
            if len(parameters_by_ordinal) == generated_count:
                break
        parameters_by_ordinal.extend(duplicate_parameters)
        parameters_by_ordinal = parameters_by_ordinal[:generated_count]
    for ordinal, parameters in enumerate(parameters_by_ordinal[:generated_count]):
        trials.append(
            _trial_for_parameters(
                ordinal=ordinal,
                parameters=parameters,
                stage="BROAD_EXPLORATION",
                evidence_level="discovery",
                project=project,
                selection=selection,
                configuration=configuration,
                benchmark=benchmark,
                execution_defaults=execution_defaults,
                build_provenance=build_provenance,
                seen_identities=seen_identities,
            )
        )
    # Static admission is represented by the immutable outcome status; valid
    # points advance to broad exploration while rejected/invalid points stay
    # visibly at the admission boundary.
    trials = [
        trial.model_copy(
            update={
                "stage": (
                    "STATIC_ADMISSION"
                    if trial.status in {"INVALID", "REJECTED"}
                    else "BROAD_EXPLORATION"
                ),
                "compact_outcome": _compact_outcome(
                    trial.model_copy(
                        update={
                            "stage": (
                                "STATIC_ADMISSION"
                                if trial.status in {"INVALID", "REJECTED"}
                                else "BROAD_EXPLORATION"
                            )
                        }
                    )
                ),
            }
        )
        for trial in trials
    ]
    if any(trial.status == "INVALID" for trial in trials):
        errors.append(
            "one or more generated combinations fail configuration validation"
        )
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
        available_bars = int(
            (selection.requested_end - selection.requested_start).total_seconds() // 60
        )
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
    neighborhood_budget = min(
        MAX_PLATEAU_SEEDS,
        request.stage_budgets.get("neighborhood_selection", MAX_PLATEAU_SEEDS),
    )
    stage_budgets = {
        "static_admission": len(trials),
        "broad_exploration": len(trials),
        "neighborhood_selection": neighborhood_budget,
        "local_refinement": (
            min(
                MAX_PLATEAU_SEEDS * MAX_LOCAL_NEIGHBORHOOD_SIZE,
                request.stage_budgets.get(
                    "local_refinement", MAX_PLATEAU_SEEDS * MAX_LOCAL_NEIGHBORHOOD_SIZE
                ),
            )
            if request.execution_mode == "parameter_search" and len(trials) >= 256
            else request.stage_budgets.get("local_refinement", 0)
        ),
        "finalist_replay": min(
            MAX_FINALISTS,
            request.stage_budgets.get("finalist_replay", MAX_FINALISTS),
        ),
    }
    stage_policy = {
        "version": (
            SEARCH_POLICY_VERSION
            if request.execution_mode == "parameter_search"
            else "deterministic-staged-search/v1"
        ),
        "seed": seed,
        "stage_order": list(_STAGE_ORDER),
        "stage_boundaries": {
            "static_admission": "before any replay",
            "broad_exploration": "training/development range only",
            "neighborhood_selection": "hard-gated development outcomes only",
            "local_refinement": "distinct neighborhoods on training/development range only",
            "finalist_replay": "full canonical evidence after development freeze",
        },
        "stage_budgets": stage_budgets,
        "requested_stage_budgets": {
            key: request.stage_budgets[key] for key in sorted(request.stage_budgets)
        },
        "fidelity": {
            "discovery": "canonical strict replay on the declared development range",
            "finalist": "canonical strict replay with complete evidence partitions",
        },
        "mapping": "seeded_scrambled_sobol_digital_net/v1",
        "ranking_inputs": [
            "hard_gates",
            SEARCH_SELECTION_METRIC,
            "max_drawdown",
            "worst_quarterly_return",
            "max_concurrent_effective_orders",
            "turnover",
            "configuration_identity",
        ],
        "deduplication": "configuration_identity_once_with_immutable_duplicate_outcome",
        "holdout_exposed": False,
    }
    if request.execution_mode == "parameter_search":
        stage_policy.update(
            {
                "selection_metric": SEARCH_SELECTION_METRIC,
                "selection_metric_identity": SEARCH_SELECTION_METRIC_IDENTITY,
            }
        )
    replayable_count = sum(trial.status == "PENDING" for trial in trials)
    capacity_calibration = capacity_calibration_for_plan(
        available_bars=available_bars,
        trial_count=replayable_count,
    )
    storage_estimate_bytes = replayable_count * max(20_000, available_bars * 256)
    projected_canonical_trial_count = (
        replayable_count
        if request.execution_mode == "selected_configuration"
        else replayable_count
        + stage_budgets["local_refinement"]
        + stage_budgets["finalist_replay"]
    )
    selected_capacity_receipt = None
    selected_scope = None
    if (
        request.execution_mode == "selected_configuration"
        and replayable_count == 1
        and capacity_calibration.status in {"UNQUALIFIED", "ENVIRONMENT_SPECIFIC"}
        and selection.role == "strict_replay"
        and selection.strict_replay_readiness == "ready"
        and ticket118_development_range(
            selection.requested_start, selection.requested_end
        )
        is not None
        and trials[0].planned_engine_configuration_identity
        and trials[0].planned_execution_identity
    ):
        effective_execution = {
            key: configuration.effective.get(key)
            for key in ("fill", "fees", "slippage", "exchange_rules")
        }
        selected_scope = selected_configuration_capacity_scope(
            dataset_identity=selection.dataset_identity,
            range_identity=selection.range_identity,
            benchmark_artifact_ids=cast(
                ResearchBenchmarkSelection, benchmark
            ).artifact_ids,
            requested_start=selection.requested_start,
            requested_end=selection.requested_end,
            planned_engine_configuration_identity=trials[
                0
            ].planned_engine_configuration_identity,
            effective_configuration_identity=content_identity(
                "ticket177-effective-configuration/v1", configuration.effective
            ),
            execution_policy_identity=content_identity(
                "ticket177-strict-replay-policy/v1",
                {
                    "strict_replay": True,
                    "execution_mode": request.execution_mode,
                    "engine_identity": SEARCH_ENGINE_IDENTITY,
                    "planned_execution_identity": trials[0].planned_execution_identity,
                    "effective_execution": effective_execution,
                },
            ),
            engine_identity=SEARCH_ENGINE_IDENTITY,
            range_length_bars=available_bars,
            source_revision=build_provenance.source_revision,
        )
        selected_capacity_receipt = load_selected_capacity_receipt(selected_scope)
    capacity_boundary = capacity_admission_for_plan(
        execution_mode=request.execution_mode,
        available_bars=available_bars,
        requested_trial_count=generated_count,
        replayable_trial_count=replayable_count,
        projected_canonical_trial_count=projected_canonical_trial_count,
        raw_combination_count=raw_count,
        finalist_count=stage_budgets["finalist_replay"],
        storage_estimate_bytes=storage_estimate_bytes,
        calibration=capacity_calibration,
        selected_capacity_receipt=selected_capacity_receipt,
    )
    if (
        request.execution_mode == "selected_configuration"
        and replayable_count == 1
        and capacity_calibration.status in {"UNQUALIFIED", "ENVIRONMENT_SPECIFIC"}
        and ticket118_development_range(
            selection.requested_start, selection.requested_end
        )
        is None
    ):
        capacity_boundary["admitted"] = False
        capacity_boundary["status"] = "UNQUALIFIED"
        capacity_boundary["issues"].append(
            {
                "code": "outside_development_range",
                "start": TICKET118_DEVELOPMENT_START.isoformat(),
                "end_exclusive": TICKET118_DEVELOPMENT_END.isoformat(),
            }
        )
        capacity_boundary["reasons"].append(
            "exact selected-configuration capacity receipt supports only verified ranges wholly inside "
            "the Ticket 118 development interval [2023-04-01, 2026-02-01) UTC"
        )
    family_payload = {
        "engine_identity": SEARCH_ENGINE_IDENTITY,
        "build_identity": build_provenance.build_identity,
        "build_provenance": build_provenance.model_dump(mode="json"),
        "project": project.id,
        "configuration": configuration.configuration_id,
        "dataset": selection.dataset_identity,
        "range": selection.range_identity,
        "benchmark": benchmark_identity,
        "execution_mode": request.execution_mode,
        "deterministic_policy": SEARCH_DETERMINISTIC_POLICY,
        "policy": stage_policy,
        "domains": [domain.model_dump(exclude_none=True) for domain in normalized],
        "trial_budget": request.trial_budget,
        "seed": seed,
        "trials": [trial.parameters for trial in trials],
    }
    if request.allow_unqualified_backtest:
        manual_allowed = (
            request.execution_mode == "selected_configuration"
            and generated_count == replayable_count == 1
            and 0 < available_bars <= MAX_SUPPORTED_SELECTED_REPLAY_BARS
            and ticket118_development_range(
                selection.requested_start, selection.requested_end
            )
            is not None
        )
        if not manual_allowed:
            errors.append(
                "Manual admission requires one selected backtest within the verified development range and single-run bar limit."
            )
        elif not capacity_boundary["admitted"]:
            capacity_boundary.update(
                admitted=True,
                status="UNQUALIFIED",
                qualification_scope="manual_single_backtest",
                issues=[],
                reasons=[],
                warnings=[
                    "Operator chose to run one exploratory backtest without workstation qualification."
                ],
            )
        family_payload["allow_unqualified_backtest"] = True
    if capacity_boundary.get("qualification_identity"):
        family_payload["selected_capacity_qualification_identity"] = capacity_boundary[
            "qualification_identity"
        ]
    family_identity = content_identity("research-search-family/v2", family_payload)
    fixed = _flatten(configuration.effective)
    for path in domain_by_path:
        fixed.pop(path, None)
    search_parameters = {domain.path: domain.values for domain in normalized}
    total_work = replayable_count * max(available_bars, 1)
    if total_work <= 100_000:
        estimated_work = "small"
    elif total_work <= 5_000_000:
        estimated_work = "moderate"
    else:
        estimated_work = "large"
    planner_warnings = (
        [
            "Broad exploration uses a seeded scrambled Sobol family; the legal Cartesian domain is not traversed as a prefix."
        ]
        if raw_count > generated_count
        else ["Broad exploration exhausts the complete admitted legal domain."]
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
    if not build_provenance.portable_reuse:
        planner_warnings.append(
            "Source/build provenance is not portable; completed evidence remains "
            "auditable but cannot qualify as candidate evidence."
        )
    additional_blockers = list(errors)
    if not capacity_boundary["admitted"]:
        errors.append(
            "capacity boundary rejected this workload: "
            + "; ".join(capacity_boundary["reasons"])
        )
    else:
        planner_warnings = [
            *planner_warnings,
            *capacity_boundary["warnings"],
        ]
    finalist_stage_reachable, finalist_stage_reachability_reasons = (
        assess_finalist_stage_reachability(
            request.execution_mode,
            trials,
            normalized,
            stage_budgets,
        )
    )
    if errors:
        finalist_stage_reachable = False
        finalist_stage_reachability_reasons.append(
            "Blocking preview validation errors prevent this plan from reaching finalist evidence."
        )
    if not capacity_boundary["admitted"]:
        finalist_stage_reachable = False
        finalist_stage_reachability_reasons.append(
            "The capacity boundary rejects this workload, so it cannot reach finalist evidence."
        )
    evidence_scope: Literal["finalist_stage_reachable", "exploratory_only"] = (
        "finalist_stage_reachable" if finalist_stage_reachable else "exploratory_only"
    )
    if not build_provenance.portable_reuse:
        capacity_calibration = capacity_calibration.model_copy(
            update={
                "status": "UNQUALIFIED",
                "estimated_runtime_seconds": None,
                "eta_confidence": "not_available",
                "warnings": sorted(
                    {
                        *capacity_calibration.warnings,
                        "capacity is withheld because the research build provenance is not portable",
                    }
                ),
            }
        )
    planner_warnings.extend(
        warning
        for warning in capacity_calibration.warnings
        if warning not in planner_warnings
    )
    preview = ResearchSearchPreview(
        valid=not errors and any(trial.status == "PENDING" for trial in trials),
        project_id=project.id,
        project_revision=project.revision,
        execution_mode=request.execution_mode,
        deterministic_policy="deterministic_staged_search/v1",
        engine_identity=SEARCH_ENGINE_IDENTITY,
        # Keep this compatibility field stable for older Studio clients.  The
        # exact reusable identity is carried in ``build_provenance`` and in
        # every trial cache key.
        build_identity=SEARCH_BUILD_IDENTITY,
        build_provenance=build_provenance,
        dataset_identity=selection.dataset_identity,
        range_identity=selection.range_identity,
        configuration_identity=configuration.configuration_id,
        evidence_scope=evidence_scope,
        finalist_stage_reachable=finalist_stage_reachable,
        finalist_stage_reachability_reasons=finalist_stage_reachability_reasons,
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
            "replayable_trial_count": sum(
                trial.status == "PENDING" for trial in trials
            ),
            "warmup_bars": configuration.review.warmup_bars,
            "fold_design": "development range only; holdout/future data sealed and never opened",
            "holdout_exposed": False,
            "stages": list(_STAGE_ORDER),
            "stage_policy": stage_policy,
            "runtime_estimate_policy": (
                "conservative replayable-trials x max(10 seconds, "
                "ceil(admitted one-minute bars / 100)) baseline"
            ),
            "capacity_calibration": capacity_calibration.model_dump(mode="json"),
            "capacity_boundary": capacity_boundary,
            "additional_blockers": additional_blockers,
            "selected_range": {
                "symbol": selection.symbol,
                "start": selection.requested_start.isoformat(),
                "end_exclusive": selection.requested_end.isoformat(),
            },
        },
        seed=seed,
        holdout_exposed=False,
        stage_policy=stage_policy,
        stage_budgets=stage_budgets,
        estimated_work=estimated_work,
        # The canonical engine processes each admitted one-minute bar.  This
        # deliberately conservative estimate scales with the selected range
        # instead of presenting every job as a ten-second run.
        estimated_runtime_seconds=(
            capacity_calibration.estimated_runtime_seconds
            if capacity_calibration.estimated_runtime_seconds is not None
            else max(10, replayable_count * max(10, math.ceil(available_bars / 100)))
            if replayable_count
            else 0
        ),
        storage_estimate_bytes=storage_estimate_bytes,
        capacity_calibration=capacity_calibration,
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
        exclude={"expected_revision", "reviewed_plan_identity"}
    )
    # The backend-normalised domains, rather than browser spelling, define the
    # request identity.  Equivalent explicit/default units, mappings, or range
    # encodings therefore share one cache identity after admission.
    request_payload["domains"] = [
        domain.model_dump(exclude_none=True) for domain in preview.normalized_domains
    ]
    request_identity = content_identity(
        "research-search-request/v2",
        request_payload,
    )
    cache_key = content_identity(
        "research-search-cache/v2",
        {"family": preview.family_identity, "request": request_identity},
    )
    return ResearchSearchIdentity(
        code="research-search/v1",
        engine_identity=preview.engine_identity,
        build_identity=preview.build_identity,
        build_provenance=preview.build_provenance,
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
    return job.model_copy(
        update={
            "trials": [
                trial.model_copy(update={"result": None}) for trial in job.trials
            ]
        }
    )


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
        return job.model_copy(
            update={
                "elapsed_seconds": elapsed,
                "activity_state": "TERMINAL",
            }
        )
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
    return job.model_copy(
        update={
            "elapsed_seconds": elapsed,
            "last_activity_at": activity_at,
            "activity_state": activity_state,
        }
    )


def materialize_public_job(job: ResearchSearchJob) -> ResearchSearchJob:
    """Return a safe operator projection without rewriting persisted diagnostics."""
    return _materialize_public_search_errors(materialize_job(job))


def _materialize_public_search_errors(job: ResearchSearchJob) -> ResearchSearchJob:
    """Keep persisted exception diagnostics private in operator responses."""
    failure: ResearchApiErrorDetail | None = None
    if job.error:
        code: Literal[
            "search_job_retryable_failure",
            "search_retry_budget_exhausted",
            "search_execution_failed",
        ]
        if job.status == "RESUMABLE" and job.failure_kind != "permanent":
            code = "search_job_retryable_failure"
        elif job.failure_kind == "transient":
            code = "search_retry_budget_exhausted"
        else:
            code = "search_execution_failed"
        failure = research_api_error_detail(code)

    trials = []
    for trial in job.trials:
        if trial.status == "FAILED" and trial.error:
            trial_failure = research_api_error_detail("trial_execution_failed")
            trial_error = f"{trial_failure.message} {trial_failure.guidance}"
            trials.append(
                trial.model_copy(
                    update={"error": trial_error, "failure": trial_failure}
                )
            )
        else:
            trials.append(trial)

    worker_history = []
    for entry in job.worker_history:
        if "error" not in entry:
            worker_history.append(entry)
            continue
        safe_error = failure or research_api_error_detail("trial_execution_failed")
        worker_history.append(
            {**entry, "error": f"{safe_error.message} {safe_error.guidance}"}
        )

    updates: dict[str, object] = {
        "trials": trials,
        "worker_history": worker_history,
    }
    if failure is not None:
        updates.update(error=f"{failure.message} {failure.guidance}", failure=failure)
    return job.model_copy(update=updates)
