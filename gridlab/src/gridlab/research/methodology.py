"""Fail-closed validation of independent fold-local evidence classifications."""

from __future__ import annotations

import hashlib
import json
import math
from copy import deepcopy
from datetime import datetime, timezone
from typing import Any

from gridlab.api.facade import BacktestSpec, _build_config, _build_strategy
from gridlab.research.development_holdout import add_months
from gridlab.research.execution_policy import require_conservative_fill_mode
from gridlab.research.parameter_space import APPROVED_RESEARCH_PARAMETER_PATHS


def _canonical(value: Any) -> str:
    return json.dumps(value, sort_keys=True, separators=(",", ":"), default=str)


def stable_identity(kind: str, value: Any) -> str:
    digest = hashlib.sha256(_canonical(value).encode("utf-8")).hexdigest()
    return f"{kind}:{digest}"


def candidate_evaluation_key(evaluation: dict[str, Any]) -> tuple[int, float, str]:
    """Rank finite objective scores first, then use canonical parameters."""
    parameters = evaluation.get("parameters")
    parameters = parameters if isinstance(parameters, dict) else {}
    try:
        score = float(evaluation.get("score"))
    except (TypeError, ValueError):
        score = float("nan")
    if evaluation.get("status") == "INVALID_CONFIGURATION":
        return 2, 0.0, _canonical(parameters)
    if isinstance(evaluation.get("score"), bool) or not math.isfinite(score):
        return 1, 0.0, _canonical(parameters)
    return 0, -score, _canonical(parameters)


def fold_selection_decision_identity(
    *,
    training_data_identity: str,
    parameter_space_identity: str,
    selection_policy_identity: str,
    candidate_evaluations: list[dict[str, Any]],
    selected_params: dict[str, Any],
) -> str:
    return stable_identity(
        "fold-local-selection-decision/v1",
        {
            "training_data_identity": training_data_identity,
            "parameter_space_identity": parameter_space_identity,
            "selection_policy_identity": selection_policy_identity,
            "candidate_evaluations": candidate_evaluations,
            "selected_params": selected_params,
        },
    )


def configuration_validation_failure(spec: dict[str, Any]) -> str | None:
    """Return a deterministic configuration error without loading market data."""
    try:
        fill = spec.get("fill")
        fill_mode = fill.get("mode") if isinstance(fill, dict) else None
        require_conservative_fill_mode(fill_mode)
        typed_spec = BacktestSpec.from_dict(spec)
        _build_config(typed_spec)
        _build_strategy(typed_spec)
    except (KeyError, TypeError, ValueError) as exc:
        return f"{type(exc).__name__}: {exc}"
    return None


def _candidate_configuration(
    base_configuration: dict[str, Any], parameters: dict[str, Any]
) -> dict[str, Any]:
    candidate = deepcopy(base_configuration)
    for dotted, value in parameters.items():
        node = candidate
        parts = dotted.split(".")
        for part in parts[:-1]:
            child = node.get(part)
            if not isinstance(child, dict):
                child = {}
                node[part] = child
            node = child
        node[parts[-1]] = value
    return candidate


def _time(value: Any) -> datetime | None:
    if not isinstance(value, str):
        return None
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    if parsed.tzinfo is None or parsed.utcoffset() is None:
        return parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone(timezone.utc)


def _artifact_identity_valid(evidence: dict[str, Any]) -> tuple[bool, str]:
    identity = evidence.get("identity")
    if not isinstance(identity, dict) or not isinstance(identity.get("artifact_id"), str):
        return False, "artifact content identity is missing"
    payload = {key: value for key, value in evidence.items() if key != "identity"}
    schema = evidence.get("schema")
    if schema == "walk-forward-return-activity-evidence/v1":
        prefix = "sha256"
        report_payload: Any = {"report": payload}
    elif schema == "panel-regime-adverse-evidence/v1":
        prefix = "sha256:sha256"
        report_payload = payload
    else:
        return False, "unsupported evidence schema for content identity"
    expected = stable_identity(prefix, payload)
    if identity.get("artifact_id") != expected:
        return False, "artifact content identity does not match the evidence payload"
    report_id = identity.get("report_id")
    if report_id is not None and report_id != stable_identity(prefix, report_payload):
        return False, "artifact report identity does not match the evidence payload"
    return True, "artifact content identity matches"


def _methodology_identity_valid(
    methodology: dict[str, Any], *, identity_kind: str
) -> bool:
    identity = methodology.get("identity")
    if not isinstance(identity, str) or not identity:
        return False
    payload = {key: value for key, value in methodology.items() if key != "identity"}
    return identity == stable_identity(identity_kind, payload)


def _valid_rolling_folds(
    folds: Any,
    methodology: dict[str, Any],
    window_contract: Any,
    *,
    required_count: int = 8,
) -> tuple[bool, str]:
    if not isinstance(folds, list) or len(folds) != required_count:
        return False, f"rolling evidence must contain exactly {required_count} folds"

    parameter_space = methodology.get("parameter_space")
    policy = methodology.get("selection_policy")
    candidate_configuration = methodology.get("candidate_configuration")
    if (
        not isinstance(parameter_space, dict)
        or not isinstance(parameter_space.get("values"), dict)
        or not isinstance(parameter_space.get("candidate_configurations"), list)
        or not isinstance(policy, dict)
        or not isinstance(candidate_configuration, dict)
        or not isinstance(candidate_configuration.get("configuration"), dict)
    ):
        return False, "methodology parameter space, policy, or candidate configuration is missing"
    base_configuration = candidate_configuration["configuration"]

    parameter_values = parameter_space["values"]
    candidate_pool = parameter_space["candidate_configurations"]
    candidate_space_identity = stable_identity(
        "candidate-space/v2",
        {
            "parameter_space": parameter_values,
            "candidate_configurations": candidate_pool,
        },
    )
    if (
        parameter_space.get("identity") != candidate_space_identity
        or len(candidate_pool) < 2
        or not all(isinstance(candidate, dict) for candidate in candidate_pool)
        or not set(parameter_values).issubset(APPROVED_RESEARCH_PARAMETER_PATHS)
    ):
        return False, "methodology candidate pool is incomplete or has a mismatched identity"
    policy_payload = {key: value for key, value in policy.items() if key != "identity"}
    selection_policy_identity = stable_identity("fold-selection-policy/v1", policy_payload)
    if policy.get("identity") != selection_policy_identity:
        return False, "methodology selection policy identity does not match its contract"

    unique_pool = {_canonical(candidate) for candidate in candidate_pool}
    if len(unique_pool) != len(candidate_pool):
        return False, "methodology candidate pool repeats a configuration"
    for candidate in candidate_pool:
        if set(candidate) != set(parameter_values) or any(
            value not in parameter_values[path] for path, value in candidate.items()
        ):
            return False, "methodology candidate pool falls outside its declared parameter space"

    contract = window_contract if isinstance(window_contract, dict) else {}
    development = contract.get("development")
    development = development if isinstance(development, dict) else {}
    source_origin_identity = contract.get("source_origin_identity")
    development_start = _time(development.get("start"))
    development_end = _time(development.get("end_exclusive"))
    development_dataset_identity = development.get("dataset_identity")
    locked_holdout = contract.get("locked_holdout")
    locked_holdout = locked_holdout if isinstance(locked_holdout, dict) else {}
    if (
        development.get("status") != "READY"
        or development_start is None
        or development_end is None
        or not isinstance(development_dataset_identity, str)
        or not development_dataset_identity
        or not isinstance(source_origin_identity, str)
        or not source_origin_identity
    ):
        return False, "walk-forward development data identity or boundaries are missing"
    if development_end != add_months(development_start, 48):
        return False, "walk-forward contract does not preserve the 48-month development and sealed holdout boundary"
    if (
        locked_holdout.get("values_read") is not False
        or locked_holdout.get("values_exposed") is not False
    ):
        return False, "locked holdout values must remain unread and unexposed"
    first_training_start = development_start

    for expected_fold, fold in enumerate(folds, start=1):
        if not isinstance(fold, dict) or fold.get("fold") != expected_fold:
            return False, "rolling fold order or identity is invalid"
        if fold.get("path") != "rolling_primary":
            return False, "independent evidence must use the rolling primary path"
        selection = fold.get("selection")
        if (
            not isinstance(selection, dict)
            or selection.get("classification") != "genuine_fold_local_parameter_selection"
        ):
            return False, f"fold {expected_fold} is not classified as genuine fold-local selection"
        if (
            selection.get("selection_exposed") is not False
            or selection.get("candidate_pool_result_independent") is not True
            or selection.get("qualified_for_independent_oos") is not True
        ):
            return False, f"fold {expected_fold} has selection exposure or is not qualified for independent evidence"
        if (
            selection.get("candidate_count") != len(candidate_pool)
            or selection.get("parameter_space_identity") != candidate_space_identity
            or selection.get("candidate_configuration_set_identity") != candidate_space_identity
            or selection.get("selection_policy_identity") != selection_policy_identity
            or selection.get("objective") != policy_payload.get("objective")
        ):
            return False, f"fold {expected_fold} selection does not match the sealed methodology"

        evaluations = selection.get("candidate_evaluations")
        if not isinstance(evaluations, list) or len(evaluations) != len(candidate_pool):
            return False, f"fold {expected_fold} is missing its declared candidate evaluations"
        evaluation_parameters = [
            _canonical(item.get("parameters"))
            for item in evaluations
            if isinstance(item, dict) and isinstance(item.get("parameters"), dict)
        ]
        if len(evaluation_parameters) != len(evaluations) or set(evaluation_parameters) != unique_pool:
            return False, f"fold {expected_fold} evaluations do not match the declared candidate pool"
        for evaluation in evaluations:
            if not isinstance(evaluation, dict) or not isinstance(
                evaluation.get("parameters"), dict
            ):
                return False, f"fold {expected_fold} has a malformed candidate evaluation"
            expected_failure = configuration_validation_failure(
                _candidate_configuration(base_configuration, evaluation["parameters"])
            )
            status = evaluation.get("status")
            failures = evaluation.get("failure_reasons")
            if expected_failure is not None:
                if (
                    status != "INVALID_CONFIGURATION"
                    or evaluation.get("score") is not None
                    or failures != [expected_failure]
                ):
                    return False, f"fold {expected_fold} misclassifies an invalid candidate configuration"
            elif status != "COMPLETED" or failures not in (None, []):
                return False, f"fold {expected_fold} candidate evaluation outcome is missing or invalid"
        finite_scores = 0
        for evaluation in evaluations:
            if not isinstance(evaluation, dict):
                return False, f"fold {expected_fold} has a malformed candidate evaluation"
            score = evaluation.get("score")
            try:
                finite = not isinstance(score, bool) and math.isfinite(float(score))
            except (TypeError, ValueError):
                finite = False
            finite_scores += int(finite)
        if finite_scores < 2:
            return False, f"fold {expected_fold} has fewer than two finite-scored candidates"
        if evaluations != sorted(evaluations, key=candidate_evaluation_key):
            return False, f"fold {expected_fold} scores do not follow the declared ranking policy"
        selected_params = fold.get("selected_params")
        if not evaluations or evaluations[0].get("parameters") != selected_params:
            return False, f"fold {expected_fold} selected parameters do not match the ranking"

        expected_configuration_identity = stable_identity(
            "fold-selected-configuration/v1",
            {
                "base": base_configuration,
                "params": selected_params,
            },
        )
        if selection.get("selected_configuration_identity") != expected_configuration_identity:
            return False, f"fold {expected_fold} selected configuration identity is invalid"

        training = fold.get("training")
        test = fold.get("test")
        identities = fold.get("data_identities")
        training_id = identities.get("training") if isinstance(identities, dict) else None
        test_id = identities.get("test") if isinstance(identities, dict) else None
        if not isinstance(training, dict) or not isinstance(test, dict):
            return False, f"fold {expected_fold} has no train/test boundaries"
        training_start = _time(training.get("start"))
        training_end = _time(training.get("end_exclusive"))
        test_start = _time(test.get("start"))
        test_end = _time(test.get("end_exclusive"))
        if any(value is None for value in (training_start, training_end, test_start, test_end)):
            return False, f"fold {expected_fold} has incomplete train/test boundaries"
        assert training_start is not None
        assert training_end is not None
        assert test_start is not None
        assert test_end is not None
        expected_train_start = add_months(first_training_start, (expected_fold - 1) * 3)
        if (
            training_start != expected_train_start
            or training_end != add_months(training_start, 24)
            or test_start != training_end
            or test_end != add_months(test_start, 3)
        ):
            return False, f"fold {expected_fold} does not match the fixed 24-month/3-month calendar geometry"
        if training_end > test_start:
            return False, f"fold {expected_fold} training includes later test data"
        if training_start < development_start or test_end > development_end:
            return False, f"fold {expected_fold} falls outside its declared development range"
        for data_identity in (training_id, test_id):
            if not isinstance(data_identity, dict) or not all(
                isinstance(data_identity.get(field), str) and data_identity[field]
                for field in ("dataset_identity", "range_identity")
            ):
                return False, f"fold {expected_fold} is missing train/test data identities"
        expected_training_range = stable_identity(
            "walk-forward-training-range/v1",
            {
                "source_origin_identity": source_origin_identity,
                "start": training_start.isoformat(),
                "end_exclusive": training_end.isoformat(),
            },
        )
        expected_test_range = stable_identity(
            "walk-forward-test-range/v1",
            {
                "source_origin_identity": source_origin_identity,
                "start": test_start.isoformat(),
                "end_exclusive": test_end.isoformat(),
            },
        )
        if (
            training_id.get("range_identity") != expected_training_range
            or test_id.get("range_identity") != expected_test_range
        ):
            return False, f"fold {expected_fold} range identities do not match its development boundaries"
        if (
            selection.get("training_data_identity") != training_id["dataset_identity"]
            or selection.get("test_data_identity") != test_id["dataset_identity"]
        ):
            return False, f"fold {expected_fold} data identities do not match selection inputs"
        expected_decision_identity = fold_selection_decision_identity(
            training_data_identity=training_id["dataset_identity"],
            parameter_space_identity=candidate_space_identity,
            selection_policy_identity=selection_policy_identity,
            candidate_evaluations=evaluations,
            selected_params=selected_params,
        )
        if selection.get("decision_identity") != expected_decision_identity:
            return False, f"fold {expected_fold} selection decision identity is invalid"

    return True, "all rolling folds use past-only training and bound independent selection"


def _ticket16_independent(
    evidence: dict[str, Any],
) -> tuple[bool, str]:
    identity_ok, identity_reason = _artifact_identity_valid(evidence)
    if not identity_ok:
        return False, identity_reason
    methodology = evidence.get("methodology")
    if not isinstance(methodology, dict) or not _methodology_identity_valid(
        methodology, identity_kind="walk-forward-methodology/v1"
    ):
        return False, "Ticket 16 methodology identity is missing or invalid"
    window_contract = evidence.get("data_window_contract")
    valid, reason = _valid_rolling_folds(
        evidence.get("folds"), methodology, window_contract
    )
    if not valid:
        return False, reason
    window_contract = window_contract if isinstance(window_contract, dict) else {}
    development = window_contract.get("development")
    development = development if isinstance(development, dict) else {}
    bindings = methodology.get("evidence_binding")
    bindings = bindings if isinstance(bindings, dict) else {}
    identity = evidence.get("identity")
    identity = identity if isinstance(identity, dict) else {}
    if (
        bindings.get("execution_configuration_identity")
        != identity.get("execution_configuration_identity")
        or bindings.get("development_dataset_identity")
        != identity.get("development_dataset_identity")
        or bindings.get("development_dataset_identity")
        != development.get("dataset_identity")
    ):
        return False, "Ticket 16 candidate and development identities are not bound to its methodology"
    independent = methodology.get("independent_oos_evidence")
    if not isinstance(independent, dict):
        return False, "independent out-of-sample classification is missing"
    if (
        independent.get("classification") != "independent_out_of_sample_evidence"
        or independent.get("eligible") is not True
        or independent.get("evidence_path") != "rolling_primary"
        or independent.get("selection_exposed") is not False
        or independent.get("fold_count") != 8
        or independent.get("candidate_space_identity")
        != methodology["parameter_space"].get("identity")
        or independent.get("selection_policy_identity")
        != methodology["selection_policy"].get("identity")
    ):
        return False, str(independent.get("reason") or "Ticket 16 evidence is not independently selected")
    return True, reason


def independent_fold_local_evidence(
    artifact: dict[str, Any] | None,
) -> tuple[bool, str]:
    """Validate Ticket 16 or Ticket 17 evidence and its immutable identities."""
    evidence = artifact if isinstance(artifact, dict) else {}
    schema = evidence.get("schema")
    if schema == "walk-forward-return-activity-evidence/v1":
        return _ticket16_independent(evidence)
    if schema != "panel-regime-adverse-evidence/v1":
        return False, "unsupported evidence schema for independent fold-local qualification"

    identity_ok, identity_reason = _artifact_identity_valid(evidence)
    if not identity_ok:
        return False, identity_reason
    methodology = evidence.get("methodology")
    if not isinstance(methodology, dict) or not _methodology_identity_valid(
        methodology, identity_kind="ticket113-panel-methodology/v1"
    ):
        return False, "Ticket 17 methodology identity is missing or invalid"
    identity = evidence.get("identity")
    identity = identity if isinstance(identity, dict) else {}
    binding = methodology.get("evidence_binding")
    binding = binding if isinstance(binding, dict) else {}
    panel_contracts = evidence.get("data_window_contracts")
    panel_contracts = panel_contracts if isinstance(panel_contracts, dict) else {}
    panel = evidence.get("panel")
    if not isinstance(panel, dict):
        return False, "Ticket 17 panel evidence is missing"
    from gridlab.research.panel_robustness import PANEL_SYMBOLS, REQUIRED_PANEL_SYMBOLS

    canonical = panel.get("canonical_panel_symbols")
    proposed = panel.get("proposed_symbol")
    breadth = panel.get("breadth_rule")
    evaluation_symbols = panel.get("evaluation_symbols")
    rows = panel.get("symbol_results")
    expected_symbols = (
        list(dict.fromkeys((*PANEL_SYMBOLS, proposed)))
        if isinstance(proposed, str) and proposed
        else []
    )
    if (
        canonical != list(PANEL_SYMBOLS)
        or len(set(canonical)) != len(PANEL_SYMBOLS)
        or evaluation_symbols != expected_symbols
        or panel.get("symbols") != expected_symbols
        or not isinstance(breadth, dict)
        or breadth.get("required_symbols") != REQUIRED_PANEL_SYMBOLS
        or not isinstance(rows, list)
    ):
        return False, "Ticket 17 canonical panel or required breadth contract is invalid"
    proposed_contract = panel_contracts.get(proposed)
    proposed_contract = proposed_contract if isinstance(proposed_contract, dict) else {}
    proposed_development = proposed_contract.get("development")
    proposed_development = (
        proposed_development if isinstance(proposed_development, dict) else {}
    )
    if (
        not isinstance(binding.get("execution_configuration_identity"), str)
        or not binding.get("execution_configuration_identity")
        or binding.get("execution_configuration_identity")
        != identity.get("execution_configuration_identity")
        or not isinstance(binding.get("development_dataset_identity"), str)
        or not binding.get("development_dataset_identity")
        or binding.get("development_dataset_identity")
        != identity.get("development_dataset_identity")
        or binding.get("development_dataset_identity")
        != proposed_development.get("dataset_identity")
    ):
        return False, "Ticket 17 candidate and development identities are not bound to its methodology"

    by_symbol: dict[str, dict[str, Any]] = {}
    for row in rows:
        if not isinstance(row, dict) or not isinstance(row.get("symbol"), str):
            return False, "Ticket 17 panel contains a malformed symbol result"
        symbol = row["symbol"]
        if symbol in by_symbol:
            return False, f"Ticket 17 panel contains duplicate symbol result {symbol}"
        by_symbol[symbol] = row
    if list(by_symbol) != expected_symbols:
        return False, "Ticket 17 panel symbol results do not match its exact evaluation-symbol set"

    methodology_rows = methodology.get("symbol_results")
    if not isinstance(methodology_rows, list) or len(methodology_rows) != len(expected_symbols):
        return False, "Ticket 17 methodology omits per-symbol evidence identities"
    methodology_by_symbol = {
        item.get("symbol"): item
        for item in methodology_rows
        if isinstance(item, dict) and isinstance(item.get("symbol"), str)
    }
    if list(methodology_by_symbol) != expected_symbols:
        return False, "Ticket 17 methodology symbol identities do not match the panel"

    eligible_symbols: list[str] = []
    details: dict[str, str] = {}
    for symbol in (*PANEL_SYMBOLS, proposed):
        row = by_symbol[symbol]
        walk_forward = row.get("walk_forward")
        nested_method = walk_forward.get("methodology") if isinstance(walk_forward, dict) else None
        if (
            not isinstance(walk_forward, dict)
            or not isinstance(nested_method, dict)
            or not _methodology_identity_valid(
                nested_method, identity_kind="walk-forward-methodology/v1"
            )
        ):
            details[symbol] = "Ticket 17 walk-forward methodology identity is missing or invalid"
            continue
        nested_identity = walk_forward.get("identity")
        if (
            not isinstance(nested_identity, dict)
            or not isinstance(nested_identity.get("artifact_id"), str)
            or nested_identity.get("artifact_id")
            != methodology_by_symbol.get(symbol, {}).get("walk_forward_artifact_identity")
        ):
            details[symbol] = "Ticket 17 walk-forward artifact identity is missing or mismatched"
            continue
        folds = (walk_forward.get("rolling_primary") or {}).get("folds")
        nested_contract = walk_forward.get("data_window_contract")
        valid, reason = _valid_rolling_folds(
            folds, nested_method, nested_contract
        )
        nested_independent = nested_method.get("independent_oos_evidence")
        nested_independent = (
            nested_independent if isinstance(nested_independent, dict) else {}
        )
        summary_row = methodology_by_symbol[symbol]
        expected_reason = (
            nested_independent.get("reason")
            or row.get("reason")
            or "walk-forward methodology is unavailable for this symbol"
        )
        if (
            summary_row.get("classification")
            != nested_independent.get("classification", "not_independent_out_of_sample_evidence")
            or summary_row.get("eligible") is not (nested_independent.get("eligible") is True)
            or summary_row.get("reason") != expected_reason
            or summary_row.get("walk_forward_artifact_identity")
            != nested_identity.get("artifact_id")
            or summary_row.get("candidate_space_identity")
            != nested_independent.get("candidate_space_identity")
            or summary_row.get("selection_policy_identity")
            != nested_independent.get("selection_policy_identity")
        ):
            return False, f"Ticket 17 methodology summary for {symbol} does not match its walk-forward evidence"
        if (
            valid
            and nested_independent.get("classification") == "independent_out_of_sample_evidence"
            and nested_independent.get("eligible") is True
            and nested_independent.get("evidence_path") == "rolling_primary"
            and nested_independent.get("selection_exposed") is False
        ):
            eligible_symbols.append(symbol)
        else:
            details[symbol] = reason if not valid else str(
                (nested_independent or {}).get("reason")
                or "nested independent methodology is ineligible"
            )

    eligible_canonical = [symbol for symbol in PANEL_SYMBOLS if symbol in eligible_symbols]
    proposed_eligible = proposed in eligible_symbols
    qualifies = len(eligible_canonical) >= REQUIRED_PANEL_SYMBOLS and proposed_eligible
    economic_symbols = {
        symbol
        for symbol in expected_symbols
        if by_symbol[symbol].get("rolling_passed") is True
        and by_symbol[symbol].get("expanding_passed") is True
    }
    economic_canonical = [symbol for symbol in PANEL_SYMBOLS if symbol in economic_symbols]
    economic_proposed = proposed in economic_symbols
    if (
        breadth.get("symbols_passing") != len(economic_canonical)
        or breadth.get("proposed_symbol_passing") is not economic_proposed
        or breadth.get("passed") is not (
            len(economic_canonical) >= REQUIRED_PANEL_SYMBOLS and economic_proposed
        )
    ):
        return False, "Ticket 17 economic breadth summary does not match per-symbol economic results"
    independent = methodology.get("independent_oos_evidence")
    expected_classification = (
        "independent_out_of_sample_evidence"
        if qualifies
        else "not_independent_out_of_sample_evidence"
    )
    if (
        not isinstance(independent, dict)
        or independent.get("classification") != expected_classification
        or independent.get("eligible") is not qualifies
        or independent.get("evidence_path") != "rolling_primary"
        or independent.get("required_symbol_count") != REQUIRED_PANEL_SYMBOLS
        or independent.get("eligible_symbol_count") != len(eligible_canonical)
        or independent.get("proposed_symbol") != proposed
        or independent.get("proposed_symbol_eligible") is not proposed_eligible
        or (qualifies and independent.get("selection_exposed") is not False)
    ):
        detail = "; ".join(f"{key}: {value}" for key, value in sorted(details.items()))
        return False, (
            "Ticket 17 aggregate methodology does not match its symbol evidence. "
            + detail
        ).strip()

    joint_canonical = [
        symbol
        for symbol in PANEL_SYMBOLS
        if symbol in eligible_symbols and symbol in economic_symbols
    ]
    joint_proposed = proposed_eligible and economic_proposed
    joint_passes = len(joint_canonical) >= REQUIRED_PANEL_SYMBOLS and joint_proposed
    candidate_eligibility = methodology.get("panel_candidate_eligibility")
    if (
        not isinstance(candidate_eligibility, dict)
        or candidate_eligibility.get("classification")
        != "independent_fold_local_and_economic_panel_breadth"
        or candidate_eligibility.get("passed") is not joint_passes
        or candidate_eligibility.get("required_symbol_count") != REQUIRED_PANEL_SYMBOLS
        or candidate_eligibility.get("eligible_symbol_count") != len(joint_canonical)
        or candidate_eligibility.get("eligible_symbols") != joint_canonical
        or candidate_eligibility.get("proposed_symbol") != proposed
        or candidate_eligibility.get("proposed_symbol_eligible") is not joint_proposed
    ):
        return False, "Ticket 17 joint methodology/economic breadth does not match symbol evidence"
    if not joint_passes:
        return False, str(
            candidate_eligibility.get("reason")
            or "Ticket 17 joint methodology/economic candidate gate did not pass"
        )
    if not qualifies:
        detail = "; ".join(f"{key}: {value}" for key, value in sorted(details.items()))
        return False, (
            f"Ticket 17 requires {REQUIRED_PANEL_SYMBOLS} independent canonical panel symbols "
            f"and an independently selected proposed symbol; {len(eligible_canonical)} "
            f"canonical and proposed={proposed_eligible} qualify. {detail}"
        ).strip()
    return True, "Ticket 17 required panel symbols and proposed symbol have independent rolling folds"
