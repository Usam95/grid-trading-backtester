"""Fail-closed full-family DSR evidence for Ticket 60 candidate decisions.

The Search ledger and known inspection metadata inform provisional exposure.
This module accepts daily returns only from Ticket 118 v2 calendar evidence;
historical 48/12 artifacts are rejected before their return paths enter DSR.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from datetime import date, timedelta
from decimal import Decimal
import math
from statistics import NormalDist
from typing import Any

from gridlab.research.candidate_selection import DSR_THRESHOLD  # type: ignore[import-untyped]
from gridlab.research.development_holdout import (  # type: ignore[import-untyped]
    CONTRACT_SCHEMA as DEVELOPMENT_CALENDAR_SCHEMA,
    DERIVATION_POLICY as DEVELOPMENT_CALENDAR_POLICY,
    HOLDOUT_MONTHS,
    ROLLING_FOLDS,
    TEST_MONTHS,
    TRAIN_MONTHS,
    window_month_counts,
)
from backend.research_performance_exposure import PerformanceExposureLedger


_RESULT_STATUSES = frozenset({"COMPLETED"})
_RESULT_STATES = frozenset({"executed", "reused"})
DSR_METHOD = "ticket60-daily-newey-west-dsr/v2"
DSR_CALENDAR_SCHEMA = DEVELOPMENT_CALENDAR_SCHEMA
DSR_CALENDAR_POLICY = DEVELOPMENT_CALENDAR_POLICY
DSR_ANNUALIZATION_DAYS = 365
DSR_BENCHMARK_SHARPE = 0.0
_NORMAL = NormalDist()


def daily_dsr_inputs(ticket16_artifact: Mapping[str, Any]) -> list[float]:
    """Validate Ticket 118 v2 geometry and its primary rolling daily OOS path."""
    evidence = ticket16_artifact.get("evidence")
    window = (
        evidence.get("data_window_contract") if isinstance(evidence, Mapping) else None
    )
    geometry = window.get("geometry") if isinstance(window, Mapping) else None
    development_months, source_months = window_month_counts(
        TRAIN_MONTHS, ROLLING_FOLDS, TEST_MONTHS, HOLDOUT_MONTHS
    )
    expected_geometry = {
        "training_months": TRAIN_MONTHS,
        "rolling_folds": ROLLING_FOLDS,
        "test_months": TEST_MONTHS,
        "development_months": development_months,
        "holdout_months": HOLDOUT_MONTHS,
        "source_months": source_months,
    }
    if (
        not isinstance(window, Mapping)
        or window.get("schema") != DSR_CALENDAR_SCHEMA
        or window.get("policy") != DSR_CALENDAR_POLICY
        or geometry != expected_geometry
    ):
        raise ValueError(
            "Ticket 16 development calendar is stale or does not match v2 geometry"
        )
    folds = evidence.get("folds") if isinstance(evidence, Mapping) else None
    if not isinstance(folds, list) or len(folds) != ROLLING_FOLDS:
        raise ValueError("Ticket 16 v2 primary rolling path must contain four folds")
    returns: list[float] = []
    previous_day: date | None = None
    for fold in folds:
        if not isinstance(fold, Mapping) or fold.get("path") != "rolling_primary":
            raise ValueError("Ticket 16 fold is not on the primary rolling path")
        result = fold.get("results")
        test_window = fold.get("test")
        if not isinstance(result, Mapping):
            raise ValueError("Ticket 16 primary fold results are missing")
        if not isinstance(test_window, Mapping):
            raise ValueError("Ticket 16 primary fold test interval is missing")
        try:
            test_start = date.fromisoformat(str(test_window["start"])[:10])
            test_end = date.fromisoformat(str(test_window["end_exclusive"])[:10])
        except (KeyError, ValueError) as exc:
            raise ValueError(
                "Ticket 16 primary fold test interval is malformed"
            ) from exc
        month_span = (
            (test_end.year - test_start.year) * 12 + test_end.month - test_start.month
        )
        if (
            test_start.day != 1
            or test_end.day != 1
            or month_span != TEST_MONTHS
            or (previous_day is not None and (test_start - previous_day).days != 1)
        ):
            raise ValueError(
                "Ticket 16 v2 primary folds must be contiguous three-month tests"
            )
        daily = result.get("daily_flow_adjusted_returns")
        if not isinstance(daily, list) or not daily:
            raise ValueError(
                "Ticket 16 primary rolling daily return evidence is absent"
            )
        fold_total = Decimal("0")
        for row in daily:
            if not isinstance(row, Mapping):
                raise ValueError("Ticket 16 daily return row is malformed")
            try:
                day = date.fromisoformat(str(row["date"]))
                value = Decimal(str(row["return"]))
            except (KeyError, ValueError, ArithmeticError) as exc:
                raise ValueError("Ticket 16 daily return row is malformed") from exc
            if not value.is_finite():
                raise ValueError("Ticket 16 daily return is not finite")
            if previous_day is not None and (day - previous_day).days != 1:
                raise ValueError(
                    "Ticket 16 primary daily returns have duplicate or missing dates"
                )
            if not test_start <= day < test_end:
                raise ValueError(
                    "Ticket 16 daily return falls outside its primary fold"
                )
            previous_day = day
            fold_total += value
            returns.append(float(value))
        if date.fromisoformat(
            str(daily[0]["date"])
        ) != test_start or date.fromisoformat(
            str(daily[-1]["date"])
        ) != test_end - timedelta(days=1):
            raise ValueError(
                "Ticket 16 daily returns do not cover the full three-month test fold"
            )
        quarterly = Decimal(str(result.get("flow_adjusted_return")))
        if abs(fold_total - quarterly) > Decimal("0.0000000001"):
            raise ValueError(
                "Ticket 16 daily returns do not reconcile to the fold return"
            )
    return returns


def deflated_sharpe_daily(returns: Sequence[float], trial_count: int) -> dict[str, Any]:
    """Conservative daily DSR with Bartlett Newey-West serial-dependence inflation.

    Positive serial correlation inflates the sampling variance; negative
    correlation never grants extra effective observations. The lag bandwidth
    is the deterministic floor(4 * (T / 100) ** (2 / 9)) rule.
    """
    values = [float(value) for value in returns]
    n = len(values)
    if n < 30 or trial_count < 1 or any(not math.isfinite(v) for v in values):
        raise ValueError(
            "DSR requires at least 30 finite daily returns and one inspected trial"
        )
    mean = sum(values) / n
    deviations = [value - mean for value in values]
    variance = sum(value * value for value in deviations) / n
    if variance <= 0:
        raise ValueError("DSR daily return variance must be positive")
    sd = math.sqrt(variance)
    sharpe = mean / sd
    skew = sum((value / sd) ** 3 for value in deviations) / n
    kurtosis = sum((value / sd) ** 4 for value in deviations) / n
    lag = min(n - 1, max(1, math.floor(4 * (n / 100) ** (2 / 9))))
    long_run_variance = variance
    for offset in range(1, lag + 1):
        covariance = (
            sum(
                deviations[index] * deviations[index - offset]
                for index in range(offset, n)
            )
            / n
        )
        long_run_variance += 2 * (1 - offset / (lag + 1)) * covariance
    inflation = max(1.0, long_run_variance / variance)
    effective_n = n / inflation
    if effective_n < 3:
        raise ValueError(
            "serial dependence leaves too few effective daily observations"
        )
    if trial_count == 1:
        benchmark = DSR_BENCHMARK_SHARPE
    else:
        gamma = 0.5772156649015329
        benchmark = math.sqrt(inflation / n) * (
            (1 - gamma) * _NORMAL.inv_cdf(1 - 1 / trial_count)
            + gamma * _NORMAL.inv_cdf(1 - 1 / (trial_count * math.e))
        )
    shape_variance = 1 - skew * sharpe + (kurtosis - 1) * sharpe * sharpe / 4
    if shape_variance <= 0 or not math.isfinite(shape_variance):
        raise ValueError("DSR skew/kurtosis variance is invalid")
    statistic = (
        (sharpe - benchmark) * math.sqrt(effective_n - 1) / math.sqrt(shape_variance)
    )
    probability = _NORMAL.cdf(statistic)
    return {
        "method": DSR_METHOD,
        "daily_observations": n,
        "annualization_days": DSR_ANNUALIZATION_DAYS,
        "annualized_sharpe": sharpe * math.sqrt(DSR_ANNUALIZATION_DAYS),
        "daily_sharpe": sharpe,
        "daily_mean": mean,
        "daily_standard_deviation": sd,
        "skew": skew,
        "kurtosis_non_excess": kurtosis,
        "newey_west_lag": lag,
        "serial_variance_inflation": inflation,
        "effective_observations": effective_n,
        "benchmark_daily_sharpe": benchmark,
        "inspected_unique_trials": trial_count,
        "probability": probability,
    }


def _value(value: Any, key: str, default: Any = None) -> Any:
    if isinstance(value, Mapping):
        return value.get(key, default)
    return getattr(value, key, default)


def _has_inspected_economic_result(trial: Any) -> bool:
    """Whether this ledger row records a completed, rankable execution result."""
    if _value(trial, "status") not in _RESULT_STATUSES:
        return False
    if _value(trial, "execution_state") not in _RESULT_STATES:
        return False
    summary = _value(trial, "result_summary", {})
    result = _value(trial, "result")
    return bool(
        _value(trial, "result_id")
        or _value(trial, "artifact_id")
        or (isinstance(summary, Mapping) and summary)
        or isinstance(result, Mapping)
    )


def _inspected_configuration_identities(trials: Sequence[Any]) -> set[str]:
    identities: set[str] = set()
    for trial in trials:
        if not _has_inspected_economic_result(trial):
            continue
        identity = _value(trial, "configuration_identity")
        if not isinstance(identity, str) or not identity:
            raise ValueError(
                "inspected Search trial has no configuration identity; "
                "multiple-testing exposure cannot be deduplicated"
            )
        identities.add(identity)
    return identities


def evaluate_search_family_dsr(
    search_job: Any,
    *,
    candidate_ordinal: int,
    ticket16_artifact: Mapping[str, Any] | None,
    exposure_ledger: PerformanceExposureLedger | None = None,
) -> dict[str, Any]:
    """Describe full-family DSR availability for one candidate, fail closed.

    The function accepts the complete terminal ``ResearchSearchJob`` rather
    than a caller-provided trial list or count.  It counts unique configuration
    identities only when a completed executed/reused trial has an economic
    result.  Structurally rejected points and duplicate rows without their own
    performance result do not inflate that count.

    A numeric probability requires Ticket 16's full daily return path. The
    result remains ineligible until the project also proves that this ledger
    covers every performance result inspected for selection, including any
    prior symbol and rule exploration outside this Search job.
    """
    trials = _value(search_job, "trials")
    if not isinstance(trials, Sequence) or isinstance(trials, (str, bytes)):
        raise ValueError("complete Search family trial ledger is unavailable")
    if _value(search_job, "status") != "COMPLETED":
        raise ValueError("Search job must be complete before DSR family evaluation")
    if not trials:
        raise ValueError("complete Search family has no trial ledger")

    ordinals = [_value(trial, "ordinal") for trial in trials]
    if any(type(ordinal) is not int for ordinal in ordinals) or len(
        set(ordinals)
    ) != len(ordinals):
        raise ValueError(
            "complete Search family contains missing or duplicate trial ordinals"
        )

    planned_count = _value(search_job, "planned_trials")
    if type(planned_count) is not int or planned_count != len(trials):
        raise ValueError(
            "complete Search family ledger does not match its planned trial count"
        )
    if any(_value(trial, "status") in {"PENDING", "RUNNING"} for trial in trials):
        raise ValueError("complete Search family contains a nonterminal trial")

    selected = next(
        (trial for trial in trials if _value(trial, "ordinal") == candidate_ordinal),
        None,
    )
    if selected is None:
        raise ValueError(
            "selected candidate is not present in the complete Search family"
        )

    search_identities = _inspected_configuration_identities(trials)
    search_count = len(search_identities)
    # An incomplete inventory may add known inspections, but cannot confer
    # completeness or reduce the Search job's independently observed count.
    known_identities = set(search_identities)
    if exposure_ledger is not None:
        known_identities.update(
            row.configuration_identity
            for row in exposure_ledger.records
            if row.state == "inspected"
            and row.lineage_state == "known"
            and row.configuration_identity
        )
    family_count = len(known_identities)
    inventory_proven = bool(
        exposure_ledger and exposure_ledger.is_usable_for_complete_dsr
    )
    blockers = (
        []
        if inventory_proven
        else [
            "complete cross-research performance-selection exposure is not proven by this Search job alone"
        ]
    )
    if not inventory_proven and exposure_ledger is not None:
        blockers.extend(
            reason
            for reason in exposure_ledger.unknown_reasons
            if reason not in blockers
        )
    calculation: dict[str, Any] | None = None
    if not isinstance(ticket16_artifact, Mapping):
        blockers.insert(0, "standalone Ticket 16 development artifact is unavailable")
    else:
        try:
            calculation = deflated_sharpe_daily(
                daily_dsr_inputs(ticket16_artifact), family_count
            )
        except ValueError as exc:
            blockers.insert(0, str(exc))

    probability = (
        calculation.get("probability") if calculation and inventory_proven else None
    )
    eligible = probability is not None and probability >= DSR_THRESHOLD
    if probability is not None and not eligible:
        blockers.append(
            "Deflated Sharpe probability is below the declared credibility threshold"
        )
    return {
        "status": "EVALUATED" if probability is not None else "NOT_EVALUATED",
        "eligible": eligible,
        "candidate_ordinal": candidate_ordinal,
        "search_family_identity": _value(
            _value(search_job, "preview"), "family_identity"
        ),
        "family_trial_count": len(trials),
        "nonduplicated_trial_count": family_count,
        "search_inspected_trial_count": search_count,
        "exposure_snapshot_identity": (
            exposure_ledger.snapshot_identity if exposure_ledger else None
        ),
        "threshold": DSR_THRESHOLD,
        "dsr_probability": probability,
        "provisional_calculation": calculation,
        "semantics": DSR_METHOD,
        "blockers": blockers,
    }
