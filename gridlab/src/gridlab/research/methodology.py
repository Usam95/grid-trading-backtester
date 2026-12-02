"""Fail-closed validation of independent fold-local evidence classifications."""

from __future__ import annotations

import json
import math
from datetime import datetime, timezone
from typing import Any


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


def _add_months(value: datetime, count: int) -> datetime:
    month_index = value.year * 12 + value.month - 1 + count
    return datetime(month_index // 12, month_index % 12 + 1, 1, tzinfo=timezone.utc)


def _valid_rolling_folds(
    folds: Any,
    *,
    required_count: int = 8,
) -> tuple[bool, str]:
    if not isinstance(folds, list) or len(folds) != required_count:
        return False, f"rolling evidence must contain exactly {required_count} folds"
    for expected_fold, fold in enumerate(folds, start=1):
        if not isinstance(fold, dict) or fold.get("fold") != expected_fold:
            return False, "rolling fold order or identity is invalid"
        if fold.get("path") != "rolling_primary":
            return False, "independent evidence must use the rolling primary path"
        selection = fold.get("selection")
        if not isinstance(selection, dict) or selection.get("classification") != "genuine_fold_local_parameter_selection":
            return False, f"fold {expected_fold} is not classified as genuine fold-local selection"
        if selection.get("selection_exposed") is not False:
            return False, f"fold {expected_fold} has missing or positive selection exposure"
        if selection.get("qualified_for_independent_oos") is not True:
            return False, f"fold {expected_fold} is not qualified for independent out-of-sample evidence"
        if not isinstance(selection.get("candidate_count"), int) or selection["candidate_count"] < 2:
            return False, f"fold {expected_fold} did not select among distinct candidates"
        if not all(
            isinstance(selection.get(field), str) and selection[field]
            for field in (
                "parameter_space_identity",
                "selection_policy_identity",
                "selected_configuration_identity",
                "training_data_identity",
                "test_data_identity",
                "decision_identity",
                "objective",
            )
        ):
            return False, f"fold {expected_fold} is missing bound selection or data identities"
        evaluations = selection.get("candidate_evaluations")
        if not isinstance(evaluations, list) or len(evaluations) != selection["candidate_count"]:
            return False, f"fold {expected_fold} is missing its declared candidate evaluations"
        unique_parameters: set[str] = set()
        finite_scores = 0
        for evaluation in evaluations:
            if not isinstance(evaluation, dict) or not isinstance(evaluation.get("parameters"), dict):
                return False, f"fold {expected_fold} has a malformed candidate evaluation"
            key = json.dumps(evaluation["parameters"], sort_keys=True, separators=(",", ":"), default=str)
            if key in unique_parameters:
                return False, f"fold {expected_fold} repeats a candidate configuration"
            unique_parameters.add(key)
            try:
                score = float(evaluation.get("score"))
            except (TypeError, ValueError):
                continue
            if math.isfinite(score):
                finite_scores += 1
        if finite_scores < 2:
            return False, f"fold {expected_fold} has fewer than two finite-scored candidates"
        expected_ranking = sorted(
            evaluations,
            key=lambda evaluation: (
                (0, -float(evaluation["score"]), json.dumps(evaluation["parameters"], sort_keys=True, separators=(",", ":"), default=str))
                if isinstance(evaluation.get("score"), (int, float))
                and math.isfinite(float(evaluation["score"]))
                else (1, 0.0, json.dumps(evaluation["parameters"], sort_keys=True, separators=(",", ":"), default=str))
            ),
        )
        if [item["parameters"] for item in evaluations] != [
            item["parameters"] for item in expected_ranking
        ]:
            return False, f"fold {expected_fold} candidate scores do not follow the declared ranking policy"
        if not evaluations or evaluations[0].get("parameters") != fold.get("selected_params"):
            return False, f"fold {expected_fold} selected parameters do not match the recorded ranking"
        training = fold.get("training")
        test = fold.get("test")
        identities = fold.get("data_identities")
        training_id = identities.get("training") if isinstance(identities, dict) else None
        test_id = identities.get("test") if isinstance(identities, dict) else None
        if not isinstance(training, dict) or not isinstance(test, dict):
            return False, f"fold {expected_fold} has no train/test boundaries"
        training_start = _time(training.get("start")) if isinstance(training, dict) else None
        training_end = _time(training.get("end_exclusive"))
        test_start = _time(test.get("start"))
        test_end = _time(test.get("end_exclusive"))
        if (
            training_start is None
            or training_end is None
            or test_start is None
            or test_end is None
        ):
            return False, f"fold {expected_fold} has incomplete train/test boundaries"
        expected_train_start = (
            training_start
            if expected_fold == 1
            else _add_months(_time(folds[0]["training"]["start"]), (expected_fold - 1) * 3)
        )
        if (
            training_start != expected_train_start
            or training_end != _add_months(training_start, 24)
            or test_start != training_end
            or test_end != _add_months(test_start, 3)
        ):
            return False, f"fold {expected_fold} does not match the fixed 24-month/3-month calendar geometry"
        if training_end > test_start:
            return False, f"fold {expected_fold} training includes later test data"
        for data_identity in (training_id, test_id):
            if not isinstance(data_identity, dict) or not all(
                isinstance(data_identity.get(field), str) and data_identity[field]
                for field in ("dataset_identity", "range_identity")
            ):
                return False, f"fold {expected_fold} is missing train/test data identities"
        if (
            selection["training_data_identity"] != training_id["dataset_identity"]
            or selection["test_data_identity"] != test_id["dataset_identity"]
        ):
            return False, f"fold {expected_fold} data identities do not match selection inputs"
    return True, "all rolling folds use past-only training and bound independent selection"


def independent_fold_local_evidence(
    artifact: dict[str, Any] | None,
) -> tuple[bool, str]:
    """Validate Ticket 16 or Ticket 17 methodology, never trust its label alone."""
    evidence = artifact if isinstance(artifact, dict) else {}
    methodology = evidence.get("methodology")
    if not isinstance(methodology, dict):
        return False, "methodology classification is missing"
    independent = methodology.get("independent_oos_evidence")
    if not isinstance(independent, dict):
        return False, "independent out-of-sample classification is missing"
    if (
        independent.get("classification") != "independent_out_of_sample_evidence"
        or independent.get("eligible") is not True
        or independent.get("evidence_path") != "rolling_primary"
        or independent.get("selection_exposed") is not False
    ):
        return False, str(
            independent.get("reason")
            or "evidence is frozen, exposed, or not classified as independent"
        )

    schema = evidence.get("schema")
    if schema == "walk-forward-return-activity-evidence/v1":
        valid, reason = _valid_rolling_folds(evidence.get("folds"))
        if not valid:
            return False, reason
        return True, reason

    if schema == "panel-regime-adverse-evidence/v1":
        panel = evidence.get("panel")
        if not isinstance(panel, dict):
            return False, "Ticket 17 panel evidence is missing"
        canonical = panel.get("canonical_panel_symbols")
        proposed = panel.get("proposed_symbol")
        required = (panel.get("breadth_rule") or {}).get("required_symbols")
        rows = panel.get("symbol_results")
        if (
            not isinstance(canonical, list)
            or not isinstance(proposed, str)
            or not isinstance(required, int)
            or not isinstance(rows, list)
        ):
            return False, "Ticket 17 panel selection boundary is incomplete"
        by_symbol = {
            row.get("symbol"): row
            for row in rows
            if isinstance(row, dict) and isinstance(row.get("symbol"), str)
        }
        eligible_symbols: list[str] = []
        details: dict[str, str] = {}
        for symbol in canonical:
            row = by_symbol.get(symbol)
            walk_forward = row.get("walk_forward") if isinstance(row, dict) else None
            if not isinstance(walk_forward, dict):
                details[symbol] = "Ticket 17 walk-forward evidence is missing"
                continue
            nested_method = walk_forward.get("methodology")
            nested_independent = (
                nested_method.get("independent_oos_evidence")
                if isinstance(nested_method, dict)
                else None
            )
            folds = (walk_forward.get("rolling_primary") or {}).get("folds")
            valid, reason = _valid_rolling_folds(folds)
            if (
                valid
                and isinstance(nested_independent, dict)
                and nested_independent.get("eligible") is True
                and nested_independent.get("evidence_path") == "rolling_primary"
                and nested_independent.get("selection_exposed") is False
            ):
                eligible_symbols.append(symbol)
            else:
                details[symbol] = (
                    reason
                    if not valid
                    else str(
                        nested_independent.get("reason")
                        if isinstance(nested_independent, dict)
                        else "nested independent methodology is missing"
                    )
                )
        proposed_row = by_symbol.get(proposed)
        proposed_ok = proposed in eligible_symbols and isinstance(proposed_row, dict)
        if len(eligible_symbols) < required or not proposed_ok:
            detail = "; ".join(f"{key}: {value}" for key, value in sorted(details.items()))
            return False, (
                f"Ticket 17 requires {required} independent panel symbols and the proposed symbol; "
                f"{len(eligible_symbols)} qualify, proposed={proposed_ok}. {detail}"
            ).strip()
        return True, "Ticket 17 required panel symbols have independent rolling fold evidence"

    return False, "unsupported evidence schema for independent fold-local qualification"
