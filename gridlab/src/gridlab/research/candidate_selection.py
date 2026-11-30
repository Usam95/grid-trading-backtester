"""Deterministic, development-only candidate selection for Ticket 18.

This module owns the search-family accounting and selection policy.  Callers
may provide an evaluator (the API uses the canonical backtest/evidence
services); the browser only receives the resulting immutable-shaped artifact.
"""

from __future__ import annotations

import hashlib
import itertools
import json
import math
from copy import deepcopy
from typing import Any, Callable

from gridlab.research.panel_robustness import (
    REQUIRED_SECTIONS as TICKET17_REQUIRED_SECTIONS,
)
from gridlab.research.execution_policy import (
    conservative_execution_policy,
    normalize_research_spec,
)
from gridlab.research.development_holdout import (
    DERIVATION_POLICY,
    split_records,
    verify_pre_sliced_development,
)
from gridlab.research.walk_forward import ROLLING_FOLDS, TEST_MONTHS, TRAIN_MONTHS


APPROVED_SEARCH_PARAMETERS = (
    "grid.initial_width",
    "grid.levels",
    "grid.spacing",
    "sizing.value",
    "grid.stop_loss_frac",
    "grid.lookback",
    "filter.oversold",
    "filter.overbought",
    "grid.confirmation",
    "grid.hysteresis",
    "grid.residence",
    "grid.cooldown",
    "grid.width",
    "grid.shift_up",
)

# Bounds are intentionally explicit even where the existing engine has wider
# bounds. They are a research contract, not a tuning suggestion.
DEFAULT_BOUNDS: dict[str, tuple[float, float]] = {
    "grid.initial_width": (0.0001, 1.0),
    "grid.levels": (2, 100),
    "grid.spacing": (0, 0),
    "sizing.value": (0.01, 245.0),
    "grid.stop_loss_frac": (0.0, 1.0),
    "grid.lookback": (2, 10_000),
    "filter.oversold": (0.0, 100.0),
    "filter.overbought": (0.0, 100.0),
    "grid.confirmation": (0, 10_000),
    "grid.hysteresis": (0.0, 1.0),
    "grid.residence": (0, 10_000),
    "grid.cooldown": (0, 10_000),
    "grid.width": (0.0001, 1.0),
    "grid.shift_up": (0.0, 1.0),
}

DSR_THRESHOLD = 0.95

#: The Ticket 17 sections that must all be computed before a candidate may be
#: published as Ticket 20 eligible. Imported from the producer so the two can
#: never drift apart into a gate that silently checks fewer sections than the
#: artifact actually declares.


def _identity(value: Any, prefix: str) -> str:
    raw = json.dumps(value, sort_keys=True, separators=(",", ":"), default=str).encode()
    return f"{prefix}:sha256:{hashlib.sha256(raw).hexdigest()}"


def _canonical(value: Any) -> str:
    return json.dumps(value, sort_keys=True, separators=(",", ":"), default=str)


def _set_path(target: dict[str, Any], dotted: str, value: Any) -> None:
    node = target
    parts = dotted.split(".")
    for part in parts[:-1]:
        node = node.setdefault(part, {})
    node[parts[-1]] = value


def _invalid_reasons(parameters: dict[str, Any]) -> list[str]:
    reasons: list[str] = []
    for key, value in parameters.items():
        if key == "grid.spacing":
            if value not in {"arithmetic", "geometric", "atr", "ARITHMETIC", "GEOMETRIC", "ATR"}:
                reasons.append(f"{key} must be an approved spacing value")
            continue
        lo, hi = DEFAULT_BOUNDS[key]
        try:
            if float(value) < lo or float(value) > hi:
                reasons.append(f"{key}={value!r} is outside [{lo}, {hi}]")
        except (TypeError, ValueError):
            reasons.append(f"{key}={value!r} is not numeric")
    return reasons


def enumerate_trials(
    search_space: dict[str, list[Any]], *, seed: int, budget: int
) -> list[dict[str, Any]]:
    """Return stable bounded trials, retaining duplicates as marked entries."""
    unknown = sorted(set(search_space) - set(APPROVED_SEARCH_PARAMETERS))
    if unknown:
        raise ValueError(f"parameters are outside the approved adaptive search space: {unknown}")
    if budget < 1:
        raise ValueError("trial budget must be positive")
    keys = sorted(search_space)
    if any(not isinstance(search_space[key], list) or not search_space[key] for key in keys):
        raise ValueError("each searched dimension must contain at least one value")
    seen: set[str] = set()
    trials: list[dict[str, Any]] = []
    for ordinal, values in enumerate(itertools.product(*(search_space[key] for key in keys))):
        if ordinal >= budget:
            break
        params = dict(zip(keys, values))
        identity = _canonical(params)
        duplicate = identity in seen
        seen.add(identity)
        invalid_reasons = _invalid_reasons(params)
        trials.append(
            {
                "ordinal": ordinal,
                "parameters": params,
                "configuration_identity": _identity(params, "configuration/v1"),
                "duplicate": duplicate,
                "valid": not invalid_reasons,
                "failure_reasons": invalid_reasons,
            }
        )
    return trials


def _gate(name: str, passed: bool, reason: str, *, source: str) -> dict[str, Any]:
    return {"name": name, "passed": bool(passed), "reason": reason, "source": source}


def _gate_values(evidence: dict[str, Any], source: str) -> list[dict[str, Any]]:
    gates = (
        evidence.get("summary", {}).get("gates", {})
        if source == "ticket16"
        else evidence.get("gates", {})
    )
    result: list[dict[str, Any]] = []

    def visit(prefix: str, value: Any) -> None:
        if isinstance(value, dict) and "passed" in value:
            result.append(_gate(prefix, value["passed"], f"{source} gate {prefix}", source=source))
        elif isinstance(value, dict):
            for name in sorted(value):
                visit(f"{prefix}.{name}" if prefix else name, value[name])

    visit("", gates)
    if not result:
        result.append(
            _gate(
                f"{source}_gates_available",
                False,
                f"{source} hard-gate artifact is unavailable",
                source=source,
            )
        )
    return result


def _development_input(base: dict[str, Any]) -> tuple[dict[str, Any], dict[str, Any]]:
    """Return a candidate base containing only verified development candles."""
    spec = deepcopy(base)
    data = spec.get("data") if isinstance(spec.get("data"), dict) else {}
    records = data.get("records")
    if not isinstance(records, list):
        return spec, {
            "schema": "development-holdout-calendar/v1",
            "policy": DERIVATION_POLICY,
            "status": "UNVERIFIED",
            "reason": "candidate evaluation requires declared calendar candle records",
            "development_only": False,
            "holdout_exposed": True,
        }

    declared_contract = (
        spec.get("development_holdout_contract")
        or data.get("development_holdout_contract")
    )
    if isinstance(declared_contract, dict):
        split = verify_pre_sliced_development(
            records,
            declared_contract,
            training_months=TRAIN_MONTHS,
            rolling_folds=ROLLING_FOLDS,
            test_months=TEST_MONTHS,
        )
    else:
        split = split_records(
            records,
            training_months=TRAIN_MONTHS,
            rolling_folds=ROLLING_FOLDS,
            test_months=TEST_MONTHS,
            source_start=data.get("start"),
            source_end=data.get("end_exclusive"),
            source_origin_identity=data.get("source_dataset_id"),
            source_dataset_identity=(
                data.get("dataset_identity") or data.get("source_dataset_identity")
            ),
            symbol=str(spec.get("symbol") or data.get("symbol") or "UNKNOWN"),
            interval=str(data.get("interval") or data.get("interval_minutes") or "unknown"),
            calendar=data.get("calendar") if isinstance(data.get("calendar"), dict) else None,
        )

    window_contract = split.contract
    spec["development_holdout_contract"] = window_contract
    spec["data"] = {
        **data,
        "kind": "dataframe",
        "records": deepcopy(split.development_records),
        "dataset_identity": window_contract["development"].get("dataset_identity"),
        "range_identity": window_contract["development"].get("range_identity"),
        "development_holdout_contract": window_contract,
    }
    return spec, window_contract


def select_candidates(
    base: dict[str, Any],
    search_space: dict[str, list[Any]],
    *,
    seed: int,
    trial_budget: int,
    ticket16: dict[str, Any],
    ticket17: dict[str, Any],
    dataset_identities: list[str],
    fixed_assumptions: dict[str, Any],
    evaluator: Callable[[dict[str, Any], int], dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """Build the one stable candidate-selection artifact for development evidence."""
    execution_policy = conservative_execution_policy()
    base = normalize_research_spec(base)
    development_base, data_window_contract = _development_input(base)
    trials = enumerate_trials(search_space, seed=seed, budget=trial_budget)
    unique_count = len({_canonical(t["parameters"]) for t in trials})
    family_id = _identity(
        {
            "seed": seed,
            "budget": trial_budget,
            "trials": [t["parameters"] for t in trials],
            "execution_policy": execution_policy,
        },
        "trial-family/v1",
    )
    outcomes: list[dict[str, Any]] = []
    for trial in trials:
        if trial["duplicate"]:
            trial["outcome"] = "DUPLICATE"
            trial["failure_reasons"] = ["duplicate configuration retained in trial family"]
            outcomes.append(trial)
            continue
        if not trial["valid"]:
            trial["outcome"] = "INVALID"
            outcomes.append(trial)
            continue
        if data_window_contract.get("development", {}).get("status") != "READY":
            trial.update(
                {
                    "outcome": "FAILED",
                    "failure_reasons": [
                        "development range is incomplete; candidate evaluation is fail-closed"
                    ],
                }
            )
            outcomes.append(trial)
            continue
        try:
            spec = deepcopy(development_base)
            for key, value in trial["parameters"].items():
                _set_path(spec, key, value)
            result = evaluator(spec, unique_count) if evaluator else {}
            metrics = result.get("metrics", result)
            dsr = metrics.get("deflated_sharpe")
            gates = _gate_values(ticket16 or {}, "ticket16") + _gate_values(
                ticket17 or {}, "ticket17"
            )
            ticket16_policy = (ticket16 or {}).get("execution_policy")
            ticket17_policy = (ticket17 or {}).get("execution_policy")
            gates.extend(
                [
                    _gate(
                        "ticket16_conservative_fill_mode",
                        isinstance(ticket16_policy, dict)
                        and ticket16_policy.get("fill_mode") == execution_policy["fill_mode"],
                        "Ticket 16 evidence must declare the frozen conservative fill mode",
                        source="ticket16",
                    ),
                    _gate(
                        "ticket17_conservative_fill_mode",
                        isinstance(ticket17_policy, dict)
                        and ticket17_policy.get("fill_mode") == execution_policy["fill_mode"],
                        "Ticket 17 evidence must declare the frozen conservative fill mode",
                        source="ticket17",
                    ),
                ]
            )
            # Ticket 17 provenance fails closed. Absent, fixture-backed, or
            # partially computed evidence must never yield Ticket 20 eligibility:
            # missing provenance is unknown, and unknown is not safe.
            provenance = (ticket17 or {}).get("provenance")
            verified_sections = (
                set(provenance.get("computed_sections") or [])
                if isinstance(provenance, dict)
                else set()
            )
            ticket17_computed = (
                isinstance(provenance, dict)
                and provenance.get("computed") is True
                and provenance.get("kind") == "COMPUTED"
                and not provenance.get("unverified_sections")
                and set(TICKET17_REQUIRED_SECTIONS).issubset(verified_sections)
            )
            gates.append(
                _gate(
                    "ticket17_computed_provenance",
                    ticket17_computed,
                    "Ticket 17 must declare every required section as computed before Ticket 20 handoff",
                    source="ticket17",
                )
            )
            gates.append(
                _gate(
                    "dsr_credibility",
                    dsr is not None and math.isfinite(float(dsr)) and float(dsr) >= DSR_THRESHOLD,
                    "DSR confidence must be at least 0.95 across the nonduplicated trial family",
                    source="ticket18",
                )
            )
            failed = [g["name"] for g in gates if not g["passed"]]
            trial.update(
                {
                    "outcome": "GATE_FAILED" if failed else "ELIGIBLE",
                    "metrics": metrics,
                    "dsr": dsr,
                    "gates": gates,
                    "failure_reasons": failed,
                }
            )
        except Exception as exc:  # every failed attempt remains auditable
            trial.update({"outcome": "FAILED", "failure_reasons": [f"evaluation failed: {exc}"]})
        outcomes.append(trial)
    eligible = [t for t in outcomes if t.get("outcome") == "ELIGIBLE"]
    eligible.sort(
        key=lambda t: (
            -float(t.get("metrics", {}).get("total_return", float("-inf"))),
            float(t.get("metrics", {}).get("max_drawdown", float("inf"))),
            -float(t.get("metrics", {}).get("n_trades", 0)),
            t["ordinal"],
        )
    )
    finalist = eligible[0] if eligible else None
    status = "ELIGIBLE_FOR_TICKET_20_HANDOFF" if finalist else "NO_ELIGIBLE_CANDIDATE"
    artifact = {
        "schema": "candidate-selection-artifact/v1",
        "status": status,
        "development_only": bool(data_window_contract.get("development_only")),
        "holdout_exposed": bool(data_window_contract.get("holdout_exposed", True)),
        "data_window_contract": data_window_contract,
        "promotion_allowed": False,
        "execution_policy": execution_policy,
        "selection_profile_identity": _identity(
            {"approved": APPROVED_SEARCH_PARAMETERS, "bounds": DEFAULT_BOUNDS}, "search-profile/v1"
        ),
        "trial_family_identity": family_id,
        "seed": seed,
        "trial_budget": trial_budget,
        "fixed_assumptions": fixed_assumptions,
        "searchable_parameters": list(APPROVED_SEARCH_PARAMETERS),
        "bounds": DEFAULT_BOUNDS,
        "dataset_identities": sorted(dataset_identities),
        "dsr": {
            "semantics": "accepted-deflated-sharpe/v1",
            "threshold": DSR_THRESHOLD,
            "return_frequency": "backend-frozen-development-returns",
            "serial_dependence": "backend-frozen",
            "higher_moments": "sample-skew-and-pearson-kurtosis",
            "nonduplicated_trial_count": unique_count,
        },
        "upstream": {
            "ticket16_artifact_id": ticket16.get("identity", {}).get("artifact_id"),
            "ticket17_artifact_id": ticket17.get("identity", {}).get("artifact_id"),
        },
        "trials": outcomes,
        "recommended_candidate": finalist,
        "rejected_candidates": [t for t in outcomes if t is not finalist],
        "finalist_rationale": "First eligible candidate under deterministic return/drawdown/activity ordering"
        if finalist
        else None,
        "ticket20_handoff_eligible": bool(finalist),
    }
    artifact["identity"] = {
        "artifact_id": _identity(artifact, "candidate-selection/v1"),
        "report_id": _identity(artifact, "candidate-selection-report/v1"),
    }
    return artifact
