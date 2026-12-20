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
    PANEL_SYMBOLS,
    QUALIFICATION_POLICY_ID,
    QUALIFICATION_TRACKS,
    REQUIRED_SECTIONS as TICKET17_REQUIRED_SECTIONS,
    required_hard_gate_manifest_for,
)
from gridlab.research.execution_policy import (
    conservative_execution_policy,
    normalize_research_spec,
)
from gridlab.research.execution_identity import execution_configuration_identity
from gridlab.research.methodology import (
    development_search_binding_identity,
    independent_fold_local_evidence,
)
from gridlab.research.qualification_policy import concentration_gate_outcome
from gridlab.research.development_holdout import (
    DERIVATION_POLICY,
    slice_development_records,
    split_records,
    verify_pre_sliced_development,
)
from gridlab.research.walk_forward import (
    REQUIRED_HARD_GATE_MANIFEST as TICKET16_REQUIRED_HARD_GATES,
    REQUIRED_SECTIONS as TICKET16_REQUIRED_SECTIONS,
    ROLLING_FOLDS,
    TEST_MONTHS,
    TRAIN_MONTHS,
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

# Ticket 18 owns a bounded legacy Search profile. Ticket 113's wider fold-local
# research catalogue is a separate contract and must not silently expand it.
APPROVED_SEARCH_PARAMETERS = tuple(DEFAULT_BOUNDS)

DSR_THRESHOLD = 0.95

#: The Ticket 17 sections that must all be computed before a candidate may be
#: published as Ticket 20 eligible. Imported from the producer so the two can
#: never drift apart into a gate that silently checks fewer sections than the
#: artifact actually declares.


def _identity(value: Any, prefix: str) -> str:
    raw = json.dumps(value, sort_keys=True, separators=(",", ":"), default=str).encode()
    return f"{prefix}:sha256:{hashlib.sha256(raw).hexdigest()}"


def _artifact_id(artifact: Any) -> str | None:
    if not isinstance(artifact, dict):
        return None
    identity = artifact.get("identity")
    if not isinstance(identity, dict):
        return None
    artifact_id = identity.get("artifact_id")
    return artifact_id if isinstance(artifact_id, str) else None


def _ticket17_development_search_binding(artifact: Any) -> dict[str, Any] | None:
    if not isinstance(artifact, dict):
        return None
    methodology = artifact.get("methodology")
    methodology = methodology if isinstance(methodology, dict) else {}
    search = methodology.get("development_search")
    identity = development_search_binding_identity(search)
    if identity is None or not isinstance(search, dict):
        return None
    top_level_search = artifact.get("development_search")
    if (
        top_level_search is not None
        and development_search_binding_identity(top_level_search) != identity
    ):
        return None
    fields = (
        "family_identity",
        "request_identity",
        "dataset_identity",
        "range_identity",
        "range_start",
        "range_end_exclusive",
        "parameter_space_identity",
        "candidate_configurations_identity",
    )
    return {
        "classification": "development_search",
        "candidate_pool_source": "normalized_search_parameter_space/v1",
        **{field: search[field] for field in fields},
        "identity": identity,
    }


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


def _artifact_for_identity(
    evidence: dict[str, Any], execution_identity: str
) -> tuple[dict[str, Any] | None, str | None]:
    """Resolve one artifact from a direct value or an identity-keyed evidence map."""
    if not isinstance(evidence, dict):
        return None, "upstream artifact is not an object"
    evidence_map = evidence.get("by_execution_configuration_identity")
    if evidence_map is not None:
        if not isinstance(evidence_map, dict):
            return None, "upstream identity map is malformed"
        artifact = evidence_map.get(execution_identity)
        if not isinstance(artifact, dict):
            return None, "no upstream artifact is bound to this execution identity"
    else:
        artifact = evidence

    identity = artifact.get("identity")
    if not isinstance(identity, dict):
        return None, "upstream artifact identity is missing"
    actual = identity.get("execution_configuration_identity")
    if actual != execution_identity:
        return (
            None,
            f"execution identity mismatch: expected {execution_identity}, received {actual!r}",
        )
    return artifact, None


def _development_contract_is_bound(
    artifact: dict[str, Any], *, source: str, symbol: str, dataset_identity: str
) -> tuple[bool, str]:
    if source == "ticket16":
        contract = artifact.get("data_window_contract")
    else:
        contracts = artifact.get("data_window_contracts")
        contract = contracts.get(symbol) if isinstance(contracts, dict) else None
    if not isinstance(contract, dict):
        return False, f"{source} development data-window contract is missing"
    development = contract.get("development")
    if (
        contract.get("development_only") is not True
        or contract.get("holdout_exposed") is not False
        or not isinstance(development, dict)
        or development.get("status") != "READY"
        or development.get("dataset_identity") != dataset_identity
    ):
        return False, f"{source} development data-window identity is missing, stale, or mismatched"
    return True, "development data-window identity matches"


def _development_identity_is_bound(
    artifact: dict[str, Any], dataset_identity: str
) -> tuple[bool, str]:
    identity = artifact.get("identity")
    if not isinstance(identity, dict):
        return False, "upstream development dataset identity is missing"
    actual = identity.get("development_dataset_identity")
    if actual != dataset_identity:
        return (
            False,
            f"development dataset identity mismatch: expected {dataset_identity!r}, received {actual!r}",
        )
    return True, "development dataset identity matches"


def _ticket17_panel_datasets_are_bound(
    artifact: dict[str, Any], *, proposed_symbol: str, primary_dataset_identity: str
) -> tuple[bool, str]:
    contracts = artifact.get("data_window_contracts")
    provenance = artifact.get("provenance")
    identities = provenance.get("dataset_identities") if isinstance(provenance, dict) else None
    if not isinstance(contracts, dict) or not isinstance(identities, dict):
        return False, "ticket17 panel development dataset identities are missing"
    symbols = set(PANEL_SYMBOLS) | {proposed_symbol}
    if set(contracts) != symbols or set(identities) != symbols:
        return False, "ticket17 panel development dataset identity set is incomplete or stale"
    for symbol in sorted(symbols):
        contract = contracts.get(symbol)
        development = contract.get("development") if isinstance(contract, dict) else None
        dataset_identity = (
            development.get("dataset_identity") if isinstance(development, dict) else None
        )
        if (
            not isinstance(contract, dict)
            or contract.get("development_only") is not True
            or contract.get("holdout_exposed") is not False
            or not isinstance(development, dict)
            or development.get("status") != "READY"
            or not isinstance(dataset_identity, str)
            or not dataset_identity
            or identities.get(symbol) != dataset_identity
        ):
            return (
                False,
                f"ticket17 development dataset identity for {symbol} is missing or mismatched",
            )
    if (
        contracts[proposed_symbol]["development"].get("dataset_identity")
        != primary_dataset_identity
    ):
        return (
            False,
            "ticket17 proposed-symbol development dataset identity does not match this trial",
        )
    return True, "ticket17 panel development dataset identities match"


def _path_value(value: Any, dotted: str) -> Any:
    current = value
    for part in dotted.split("."):
        if not isinstance(current, dict) or part not in current:
            return None
        current = current[part]
    return current


def _finite_number(value: Any) -> float | None:
    if value is None or isinstance(value, bool):
        return None
    try:
        number = float(value)
    except (TypeError, ValueError, OverflowError):
        return None
    return number if math.isfinite(number) else None


def _required_manifest_gates(
    evidence: dict[str, Any] | None,
    *,
    source: str,
    manifest: tuple[dict[str, Any], ...],
    qualification_track: str | None = None,
) -> list[dict[str, Any]]:
    artifact = evidence if isinstance(evidence, dict) else {}
    provenance = artifact.get("provenance")
    declared = provenance.get("required_gate_manifest") if isinstance(provenance, dict) else None
    manifest_matches = declared == [dict(item) for item in manifest]
    gates = [
        _gate(
            f"{source}_gate_manifest",
            manifest_matches,
            f"{source} must declare the producer-owned complete hard-gate manifest",
            source=source,
        )
    ]
    for descriptor in manifest:
        name = str(descriptor["name"])
        value = _path_value(artifact, str(descriptor["path"]))
        mode = descriptor["check"]
        passed = False
        gate_detail = f"{source} required gate {name} is missing, incomplete, or failed"
        if mode == "passed":
            passed = isinstance(value, dict) and value.get("passed") is True
        elif mode == "true":
            passed = value is True
        elif mode == "qualification_policy_identity":
            passed = (
                artifact.get("qualification_track") in QUALIFICATION_TRACKS
                and (
                    qualification_track is None
                    or artifact.get("qualification_track") == qualification_track
                )
                and artifact.get("qualification_policy_id") == QUALIFICATION_POLICY_ID
            )
        elif mode == "selected_qualification_claim":
            claims = value if isinstance(value, dict) else {}
            selected_track = qualification_track or artifact.get("qualification_track")
            selected_claim = claims.get(selected_track)
            passed = (
                selected_track in QUALIFICATION_TRACKS
                and artifact.get("qualification_track") == selected_track
                and artifact.get("qualification_policy_id") == QUALIFICATION_POLICY_ID
                and claims.get("policy_id") == QUALIFICATION_POLICY_ID
                and claims.get("selected_track") == selected_track
                and isinstance(selected_claim, dict)
                and selected_claim.get("eligible") is True
            )
        elif mode == "positive_regime_cell_concentration":
            outcome, detail = concentration_gate_outcome(value, descriptor.get("gate_id"))
            passed = outcome == "PASSED"
            gate_detail = f"{source} concentration: {detail}"
        elif mode == "fields":
            expected_fields = descriptor.get("fields", {})
            passed = (
                isinstance(value, dict)
                and bool(expected_fields)
                and all(value.get(field) is expected for field, expected in expected_fields.items())
            )
        elif mode == "named_values":
            rows = value if isinstance(value, list) else []
            key = str(descriptor["key"])
            names = list(descriptor.get("names") or [])
            by_name = {
                row.get(key): row
                for row in rows
                if isinstance(row, dict) and isinstance(row.get(key), str)
            }
            field = str(descriptor["field"])
            passed = (
                len(by_name) == len(rows)
                and set(by_name) == set(names)
                and all(by_name[item].get(field) is descriptor.get("expected") for item in names)
            )
        elif mode == "named_fields":
            rows = value if isinstance(value, list) else []
            key = str(descriptor["key"])
            names = list(descriptor.get("names") or [])
            by_name = {
                row.get(key): row
                for row in rows
                if isinstance(row, dict) and isinstance(row.get(key), str)
            }
            expected_fields = descriptor.get("fields", {})
            passed = (
                len(by_name) == len(rows)
                and set(by_name) == set(names)
                and all(
                    by_name[item].get(field) is expected
                    for item in names
                    for field, expected in expected_fields.items()
                )
            )
        elif mode == "children_passed":
            names = list(descriptor.get("names") or [])
            passed = (
                isinstance(value, dict)
                and bool(names)
                and all(
                    isinstance(value.get(item), dict) and value[item].get("passed") is True
                    for item in names
                )
            )
        elif mode == "positive_paired_cycles":
            cycle_provenance = value.get("cycle_provenance") if isinstance(value, dict) else None
            count = value.get("cycles") if isinstance(value, dict) else None
            cycle_count = _finite_number(count)
            cycle_value = _finite_number(
                cycle_provenance.get("cycle_realized_result")
                if isinstance(cycle_provenance, dict)
                else None
            )
            cycle_ids = (
                cycle_provenance.get("cycle_ids") if isinstance(cycle_provenance, dict) else None
            )
            obligation_ids = (
                cycle_provenance.get("paired_obligation_ids")
                if isinstance(cycle_provenance, dict)
                else None
            )
            passed = (
                isinstance(value, dict)
                and (_finite_number(value.get("value")) or 0.0) > 0
                and (_finite_number(value.get("flow_adjusted_return")) or 0.0) > 0
                and cycle_count is not None
                and cycle_count > 0
                and cycle_count.is_integer()
                and isinstance(cycle_provenance, dict)
                and cycle_provenance.get("computed") is True
                and cycle_provenance.get("source") == "canonical-allocation-projection/v1"
                and isinstance(cycle_provenance.get("identity"), str)
                and bool(cycle_provenance.get("identity"))
                and cycle_provenance.get("count") == int(cycle_count)
                and cycle_value is not None
                and cycle_value > 0
                and cycle_provenance.get("matches_trade_ledger") is True
                and isinstance(cycle_ids, list)
                and isinstance(obligation_ids, list)
                and len(cycle_ids) == int(cycle_count)
                and len(obligation_ids) == int(cycle_count)
                and all(isinstance(item, str) and item for item in cycle_ids)
                and all(isinstance(item, str) and item for item in obligation_ids)
                and len(set(cycle_ids)) == len(cycle_ids)
                and len(set(obligation_ids)) == len(obligation_ids)
            )
        elif mode == "computed_provenance":
            prov = value if isinstance(value, dict) else {}
            required_sections = set(
                TICKET17_REQUIRED_SECTIONS if source == "ticket17" else TICKET16_REQUIRED_SECTIONS
            )
            passed = (
                prov.get("computed") is True
                and prov.get("kind") == "COMPUTED"
                and not prov.get("unverified_sections")
                and set(prov.get("required_sections") or []) == required_sections
                and set(prov.get("computed_sections") or []) == required_sections
                and prov.get("fixture_backed") is not True
            )
        elif mode == "fold_cycle_provenance":
            folds = value if isinstance(value, list) else []
            passed = len(folds) == ROLLING_FOLDS and all(
                _fold_cycle_provenance_is_valid(fold) for fold in folds
            )
        elif mode == "independent_fold_local":
            passed, detail = independent_fold_local_evidence(
                artifact, qualification_track=qualification_track
            )
            gate_detail = f"{source} independent fold-local evidence: {detail}"
        gates.append(
            _gate(
                f"{source}_{name}",
                passed,
                gate_detail,
                source=source,
            )
        )
    return gates


def _fold_cycle_provenance_is_valid(fold: Any) -> bool:
    accounting = fold.get("cycle_accounting") if isinstance(fold, dict) else None
    if not isinstance(accounting, dict):
        return False
    provenance = accounting.get("provenance")
    cycles = accounting.get("completed_cumulative_paired_cycles")
    count = accounting.get("completed_cycle_count")
    return (
        isinstance(provenance, dict)
        and provenance.get("computed") is True
        and provenance.get("source") == "canonical-allocation-projection/v1"
        and isinstance(provenance.get("identity"), str)
        and bool(provenance.get("identity"))
        and isinstance(cycles, list)
        and count == len(cycles)
        and all(
            isinstance(cycle, dict)
            and cycle.get("status") == "FINALIZED"
            and cycle.get("provenance_available") is True
            and isinstance(cycle.get("cycle_id"), str)
            and bool(cycle.get("cycle_id"))
            and isinstance(cycle.get("paired_obligation_id"), str)
            and bool(cycle.get("paired_obligation_id"))
            for cycle in cycles
        )
    )


def _candidate_cycle_provenance_is_valid(result: dict[str, Any]) -> bool:
    provenance = result.get("paired_cycle_provenance")
    cycles = result.get("paired_cycles")
    if not isinstance(provenance, dict) or not isinstance(cycles, list):
        return False
    count = _finite_number(provenance.get("count"))
    cycle_ids = [item.get("cycle_id") for item in cycles if isinstance(item, dict)]
    obligation_ids = [item.get("paired_obligation_id") for item in cycles if isinstance(item, dict)]
    return (
        provenance.get("available") is True
        and provenance.get("source") == "canonical-allocation-projection/v1"
        and isinstance(provenance.get("identity"), str)
        and bool(provenance.get("identity"))
        and count is not None
        and count >= 0
        and count.is_integer()
        and int(count) == len(cycles)
        and len(cycle_ids) == len(cycles)
        and len(obligation_ids) == len(cycles)
        and all(isinstance(item, str) and item for item in cycle_ids)
        and all(isinstance(item, str) and item for item in obligation_ids)
        and len(set(cycle_ids)) == len(cycle_ids)
        and len(set(obligation_ids)) == len(obligation_ids)
        and all(item.get("status") == "FINALIZED" for item in cycles)
    )


def _development_input(base: dict[str, Any]) -> tuple[dict[str, Any], dict[str, Any]]:
    """Return a candidate base containing only verified development candles."""
    source_spec = dict(base)
    raw_source_data = source_spec.get("data")
    source_data: dict[str, Any] = raw_source_data if isinstance(raw_source_data, dict) else {}
    source_records = source_data.get("records")
    normalization_spec = dict(source_spec)
    normalization_spec["data"] = {
        key: value for key, value in source_data.items() if key != "records"
    }
    spec = normalize_research_spec(normalization_spec)
    data = {**spec.get("data", {}), "records": source_records}
    spec["data"] = data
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

    declared_contract = spec.get("development_holdout_contract") or data.get(
        "development_holdout_contract"
    )
    source_start = data.get("start") or records[0].get("timestamp")
    if source_start is None:
        raise ValueError("candidate source start is missing")
    if isinstance(declared_contract, dict):
        development_records, _ = slice_development_records(
            records,
            source_start=declared_contract.get("source", {}).get("start"),
            training_months=TRAIN_MONTHS,
            rolling_folds=ROLLING_FOLDS,
            test_months=TEST_MONTHS,
            require_within_development=True,
        )
        split = verify_pre_sliced_development(
            development_records,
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
            source_start=source_start,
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
    qualification_track: str = "symbol_specific",
    qualification_policy_id: str = QUALIFICATION_POLICY_ID,
    evaluator: Callable[[dict[str, Any], int], dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """Build the one stable candidate-selection artifact for development evidence."""
    execution_policy = conservative_execution_policy()
    if qualification_track not in QUALIFICATION_TRACKS:
        raise ValueError(f"unsupported qualification track: {qualification_track!r}")
    if qualification_policy_id != QUALIFICATION_POLICY_ID:
        raise ValueError(f"unsupported qualification policy: {qualification_policy_id!r}")
    ticket16 = ticket16 if isinstance(ticket16, dict) else {}
    ticket17 = ticket17 if isinstance(ticket17, dict) else {}
    development_base, data_window_contract = _development_input(base)
    development_dataset_identity = data_window_contract.get("development", {}).get(
        "dataset_identity"
    )
    development_interval = data_window_contract.get("interval")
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
    candidate_search_bindings: list[dict[str, Any] | None] = []
    for trial in trials:
        if trial.get("duplicate") or not trial.get("valid"):
            continue
        candidate_spec = deepcopy(development_base)
        for key, value in trial["parameters"].items():
            _set_path(candidate_spec, key, value)
        expected_identity = execution_configuration_identity(
            candidate_spec,
            development_dataset_identity=development_dataset_identity,
            interval=development_interval,
        )
        ticket17_candidate, _ = _artifact_for_identity(ticket17, expected_identity)
        candidate_search_bindings.append(_ticket17_development_search_binding(ticket17_candidate))
    available_search_bindings = [
        binding for binding in candidate_search_bindings if binding is not None
    ]
    binding_identities = {binding["identity"] for binding in available_search_bindings}
    source_search = (
        available_search_bindings[0]
        if available_search_bindings and len(binding_identities) == 1
        else None
    )
    outcomes: list[dict[str, Any]] = []
    for trial in trials:
        candidate_spec = deepcopy(development_base)
        for key, value in trial["parameters"].items():
            _set_path(candidate_spec, key, value)
        expected_execution_identity = execution_configuration_identity(
            candidate_spec,
            development_dataset_identity=development_dataset_identity,
            interval=development_interval,
        )
        trial["execution_configuration_identity"] = expected_execution_identity
        trial["development_dataset_identity"] = development_dataset_identity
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
            spec = candidate_spec
            evaluated = evaluator(spec, unique_count) if evaluator else {}
            result = evaluated if isinstance(evaluated, dict) else {}
            raw_metrics = result.get("metrics", result)
            metrics = raw_metrics if isinstance(raw_metrics, dict) else {}
            dsr = metrics.get("deflated_sharpe")
            ticket16_evidence, ticket16_binding_error = _artifact_for_identity(
                ticket16 or {}, expected_execution_identity
            )
            ticket17_evidence, ticket17_binding_error = _artifact_for_identity(
                ticket17 or {}, expected_execution_identity
            )
            ticket16_independent, ticket16_method_reason = independent_fold_local_evidence(
                ticket16_evidence
            )
            ticket17_independent, ticket17_method_reason = independent_fold_local_evidence(
                ticket17_evidence,
                qualification_track=qualification_track,
            )
            ticket17_search = _ticket17_development_search_binding(ticket17_evidence)
            ticket17_search_bound = source_search is not None and ticket17_search == source_search
            gates = _gate_values(ticket16_evidence or {}, "ticket16") + _gate_values(
                ticket17_evidence or {}, "ticket17"
            )
            gates.extend(
                [
                    _gate(
                        "ticket16_execution_identity",
                        ticket16_evidence is not None,
                        ticket16_binding_error or "Ticket 16 execution identity matches this trial",
                        source="ticket16",
                    ),
                    _gate(
                        "ticket17_execution_identity",
                        ticket17_evidence is not None,
                        ticket17_binding_error or "Ticket 17 execution identity matches this trial",
                        source="ticket17",
                    ),
                    _gate(
                        "ticket17_search_family_identity",
                        ticket17_search_bound,
                        "Ticket 17 evidence must bind the same immutable Search family, request, data, parameter space, and candidate set across the candidate family",
                        source="ticket17",
                    ),
                ]
            )
            ticket16_dataset_bound, ticket16_dataset_reason = (
                _development_contract_is_bound(
                    ticket16_evidence or {},
                    source="ticket16",
                    symbol=str(spec.get("symbol") or "UNKNOWN").upper(),
                    dataset_identity=str(development_dataset_identity or ""),
                )
                if ticket16_evidence is not None
                else (False, ticket16_binding_error or "ticket16 evidence is unavailable")
            )
            ticket17_dataset_bound, ticket17_dataset_reason = (
                _development_contract_is_bound(
                    ticket17_evidence or {},
                    source="ticket17",
                    symbol=str(spec.get("symbol") or "UNKNOWN").upper(),
                    dataset_identity=str(development_dataset_identity or ""),
                )
                if ticket17_evidence is not None
                else (False, ticket17_binding_error or "ticket17 evidence is unavailable")
            )
            ticket16_identity_dataset_bound, ticket16_identity_dataset_reason = (
                _development_identity_is_bound(
                    ticket16_evidence, str(development_dataset_identity or "")
                )
                if ticket16_evidence is not None
                else (False, ticket16_binding_error or "ticket16 evidence is unavailable")
            )
            ticket17_identity_dataset_bound, ticket17_identity_dataset_reason = (
                _development_identity_is_bound(
                    ticket17_evidence, str(development_dataset_identity or "")
                )
                if ticket17_evidence is not None
                else (False, ticket17_binding_error or "ticket17 evidence is unavailable")
            )
            ticket17_panel_datasets_bound, ticket17_panel_datasets_reason = (
                _ticket17_panel_datasets_are_bound(
                    ticket17_evidence,
                    proposed_symbol=str(spec.get("symbol") or "UNKNOWN").upper(),
                    primary_dataset_identity=str(development_dataset_identity or ""),
                )
                if ticket17_evidence is not None
                else (False, ticket17_binding_error or "ticket17 evidence is unavailable")
            )
            gates.extend(
                [
                    _gate(
                        "ticket16_development_dataset_identity",
                        ticket16_dataset_bound,
                        ticket16_dataset_reason,
                        source="ticket16",
                    ),
                    _gate(
                        "ticket17_development_dataset_identity",
                        ticket17_dataset_bound,
                        ticket17_dataset_reason,
                        source="ticket17",
                    ),
                    _gate(
                        "ticket16_identity_development_dataset",
                        ticket16_identity_dataset_bound,
                        ticket16_identity_dataset_reason,
                        source="ticket16",
                    ),
                    _gate(
                        "ticket17_identity_development_dataset",
                        ticket17_identity_dataset_bound,
                        ticket17_identity_dataset_reason,
                        source="ticket17",
                    ),
                    _gate(
                        "ticket17_panel_development_dataset_identities",
                        ticket17_panel_datasets_bound,
                        ticket17_panel_datasets_reason,
                        source="ticket17",
                    ),
                ]
            )
            gates.extend(
                _required_manifest_gates(
                    ticket16_evidence,
                    source="ticket16",
                    manifest=TICKET16_REQUIRED_HARD_GATES,
                )
            )
            gates.extend(
                _required_manifest_gates(
                    ticket17_evidence,
                    source="ticket17",
                    manifest=required_hard_gate_manifest_for(qualification_track),
                    qualification_track=qualification_track,
                )
            )
            ticket16_policy = (ticket16_evidence or {}).get("execution_policy")
            ticket17_policy = (ticket17_evidence or {}).get("execution_policy")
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
            final_equity = _finite_number(metrics.get("final_equity", result.get("final_equity")))
            drawdown = _finite_number(metrics.get("max_drawdown", result.get("max_drawdown")))
            total_return = _finite_number(metrics.get("total_return", result.get("total_return")))
            trade_count = _finite_number(metrics.get("n_trades", result.get("n_trades")))
            dsr_value = _finite_number(dsr)
            development = data_window_contract.get("development")
            gates.extend(
                [
                    _gate(
                        "candidate_final_equity",
                        final_equity is not None and final_equity >= 0,
                        "final equity must be present, finite, and non-negative",
                        source="ticket18",
                    ),
                    _gate(
                        "candidate_drawdown",
                        drawdown is not None,
                        "drawdown must be present and finite",
                        source="ticket18",
                    ),
                    _gate(
                        "candidate_total_return",
                        total_return is not None,
                        "total return must be present and finite",
                        source="ticket18",
                    ),
                    _gate(
                        "candidate_trade_count",
                        trade_count is not None and trade_count >= 0 and trade_count.is_integer(),
                        "trade count must be present, finite, and non-negative",
                        source="ticket18",
                    ),
                    _gate(
                        "candidate_calendar_completeness",
                        isinstance(development, dict)
                        and development.get("calendar_complete") is True,
                        "development calendar completeness must be explicitly verified",
                        source="ticket18",
                    ),
                    _gate(
                        "candidate_development_boundary",
                        data_window_contract.get("development_only") is True
                        and data_window_contract.get("holdout_exposed") is False,
                        "candidate inputs must be development-only with no holdout exposure",
                        source="ticket18",
                    ),
                    _gate(
                        "candidate_cycle_provenance",
                        _candidate_cycle_provenance_is_valid(result),
                        "candidate result must include exact canonical paired-cycle provenance",
                        source="ticket18",
                    ),
                    _gate(
                        "dsr_credibility",
                        dsr_value is not None and dsr_value >= DSR_THRESHOLD,
                        "DSR confidence must be at least 0.95 across the nonduplicated trial family",
                        source="ticket18",
                    ),
                ]
            )
            failed = [g["name"] for g in gates if not g["passed"]]
            trial.update(
                {
                    "qualification_track": qualification_track,
                    "qualification_policy_id": qualification_policy_id,
                    "outcome": "GATE_FAILED" if failed else "ELIGIBLE",
                    "metrics": metrics,
                    "dsr": dsr,
                    "execution_configuration_identity": expected_execution_identity,
                    "development_dataset_identity": development_dataset_identity,
                    "upstream_evidence": {
                        "ticket16_artifact_id": _artifact_id(ticket16_evidence),
                        "ticket17_artifact_id": _artifact_id(ticket17_evidence),
                        "execution_configuration_identity": expected_execution_identity,
                        "development_dataset_identity": development_dataset_identity,
                        "development_search_identity": (
                            ticket17_search.get("identity") if ticket17_search is not None else None
                        ),
                    },
                    "methodology": {
                        "independent_oos_evidence": {
                            "classification": "independent_out_of_sample_evidence"
                            if ticket16_independent
                            and ticket17_independent
                            and ticket17_search_bound
                            else "not_independent_out_of_sample_evidence",
                            "eligible": ticket16_independent
                            and ticket17_independent
                            and ticket17_search_bound,
                            "evidence_path": "ticket16_and_ticket17_rolling_primary",
                            "selection_exposed": False
                            if ticket16_independent
                            and ticket17_independent
                            and ticket17_search_bound
                            else None,
                            "source_search": ticket17_search,
                            "ticket16": {
                                "eligible": ticket16_independent,
                                "reason": ticket16_method_reason,
                                "artifact_id": _artifact_id(ticket16_evidence),
                            },
                            "ticket17": {
                                "eligible": ticket17_independent,
                                "reason": ticket17_method_reason,
                                "artifact_id": _artifact_id(ticket17_evidence),
                            },
                            "reason": (
                                "Both upstream artifacts use independent, past-only rolling fold selection and Ticket 17 is bound to the exact Search family."
                                if ticket16_independent
                                and ticket17_independent
                                and ticket17_search_bound
                                else "; ".join(
                                    reason
                                    for allowed, reason in (
                                        (ticket16_independent, ticket16_method_reason),
                                        (ticket17_independent, ticket17_method_reason),
                                        (
                                            ticket17_search_bound,
                                            "Ticket 17 Search family, request, data, parameter space, or candidate set is missing or inconsistent",
                                        ),
                                    )
                                    if not allowed
                                )
                            ),
                        }
                    },
                    "gates": gates,
                    "failure_reasons": failed,
                    "ineligibility_reasons": [
                        gate["reason"] for gate in gates if gate.get("passed") is not True
                    ],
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
    source_methodology = finalist.get("methodology") if finalist else None
    if source_methodology is None:
        source_methodology = next(
            (
                trial.get("methodology")
                for trial in outcomes
                if isinstance(trial.get("methodology"), dict)
                and isinstance(trial["methodology"].get("independent_oos_evidence"), dict)
                and trial["methodology"]["independent_oos_evidence"].get("eligible") is True
                and trial["methodology"]["independent_oos_evidence"].get("source_search")
                == source_search
            ),
            outcomes[0].get("methodology") if outcomes else None,
        )
    if source_methodology is None and outcomes:
        source_methodology = outcomes[0].get("methodology")
    independent_methodology = (
        source_methodology.get("independent_oos_evidence")
        if isinstance(source_methodology, dict)
        else None
    )
    independent_methodology = (
        independent_methodology if isinstance(independent_methodology, dict) else {}
    )
    upstream_independent = (
        independent_methodology.get("classification") == "independent_out_of_sample_evidence"
        and independent_methodology.get("eligible") is True
        and independent_methodology.get("selection_exposed") is False
        and isinstance(independent_methodology.get("source_search"), dict)
        and independent_methodology.get("source_search") == source_search
    )
    independent_handoff_eligible = bool(finalist) and upstream_independent
    methodology_reason = independent_methodology.get("reason")
    if not upstream_independent:
        methodology_reason = methodology_reason or (
            "Upstream evidence is not independently selected fold-local evidence."
        )
    elif not finalist:
        methodology_reason = "Independent methodology requirements passed; no Ticket 18 candidate passed all backend hard gates."
    else:
        methodology_reason = methodology_reason or (
            "The candidate uses independent, past-only rolling fold selection."
        )
    artifact = {
        "schema": "candidate-selection-artifact/v1",
        "qualification_track": qualification_track,
        "qualification_policy_id": qualification_policy_id,
        "status": status,
        "development_only": bool(data_window_contract.get("development_only")),
        "holdout_exposed": bool(data_window_contract.get("holdout_exposed", True)),
        "data_window_contract": data_window_contract,
        "promotion_allowed": False,
        "methodology": {
            "schema": "candidate-selection-methodology/v1",
            "independent_oos_evidence": {
                "classification": "independent_out_of_sample_evidence"
                if upstream_independent
                else "not_independent_out_of_sample_evidence",
                "eligible": upstream_independent,
                "evidence_path": "ticket16_and_ticket17_rolling_primary",
                "qualification_track": qualification_track,
                "qualification_policy_id": qualification_policy_id,
                "selection_exposed": False if upstream_independent else None,
                "source_search": source_search,
                "ticket16_artifact_id": independent_methodology.get("ticket16", {}).get(
                    "artifact_id"
                ),
                "ticket17_artifact_id": independent_methodology.get("ticket17", {}).get(
                    "artifact_id"
                ),
                "reason": methodology_reason,
            },
            "ticket20_candidate_handoff": {
                "eligible": independent_handoff_eligible,
                "reason": None
                if independent_handoff_eligible
                else "A finalist must pass all Ticket 18 hard gates and the independent methodology prerequisite.",
            },
        },
        "execution_policy": execution_policy,
        "selection_profile_identity": _identity(
            {
                "approved": APPROVED_SEARCH_PARAMETERS,
                "bounds": DEFAULT_BOUNDS,
                "qualification_track": qualification_track,
                "qualification_policy_id": qualification_policy_id,
            },
            "search-profile/v2",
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
            "ticket16_artifact_id": _artifact_id(ticket16),
            "ticket17_artifact_id": _artifact_id(ticket17),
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
