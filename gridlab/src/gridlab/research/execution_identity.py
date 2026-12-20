"""Shared identity for development-only candidate execution evidence.

The identity intentionally separates the development dataset identity from
source/holdout metadata.  The former is a content identity produced by the
Ticket 101 boundary; the latter must never make otherwise identical candidate
executions look comparable when their admitted candles differ.
"""

from __future__ import annotations

import hashlib
import json
from copy import deepcopy
from typing import Any

from gridlab.research.execution_policy import (
    conservative_execution_policy,
    normalize_research_spec,
)


EXECUTION_CONFIGURATION_SCHEMA = "execution-configuration/v1"
EVIDENCE_POLICY_IDENTITY = "ticket16-18-development-hard-gates/v2"

_NON_EXECUTION_KEYS = {
    "data",
    "development_holdout_contract",
    "development_holdout_contracts",
    "panel_data",
    "panel_contract",
    "panel_space",
    # Qualification is bound independently from the execution assumptions.
    "qualification_track",
    "qualification_policy_id",
    "n_trials",
    "dataset_identities",
    "execution",
    "venue",
}


def _data_section(spec: dict[str, Any]) -> dict[str, Any]:
    value = spec.get("data")
    return value if isinstance(value, dict) else {}


def _interval(spec: dict[str, Any]) -> str | None:
    data = _data_section(spec)
    value = data.get("interval") or data.get("interval_minutes") or spec.get("interval")
    if value is None:
        return None
    if isinstance(value, (int, float)):
        return f"{value:g}m"
    return str(value).strip().lower()


def execution_configuration_payload(
    spec: dict[str, Any],
    *,
    development_dataset_identity: str | None,
    interval: str | None = None,
) -> dict[str, Any]:
    """Return the normalized, auditable inputs covered by the shared identity."""
    normalized = normalize_research_spec(deepcopy(spec))
    data = _data_section(normalized)
    execution = {key: value for key, value in normalized.items() if key not in _NON_EXECUTION_KEYS}
    effective_configuration = {
        key: normalized[key] for key in ("fees", "slippage", "fill", "exchange_rules")
    }
    execution["symbol"] = str(normalized.get("symbol") or data.get("symbol") or "UNKNOWN").upper()
    return {
        "schema": EXECUTION_CONFIGURATION_SCHEMA,
        "execution": execution,
        "development_dataset_identity": development_dataset_identity,
        "interval": (
            str(interval).strip().lower() if interval is not None else _interval(normalized)
        ),
        "execution_policy": conservative_execution_policy(effective_configuration),
        "evidence_policy_identity": EVIDENCE_POLICY_IDENTITY,
    }


def execution_configuration_identity(
    spec: dict[str, Any],
    *,
    development_dataset_identity: str | None,
    interval: str | None = None,
) -> str:
    """Hash the effective strategy, execution, allocation, and dev-data inputs."""
    payload = execution_configuration_payload(
        spec,
        development_dataset_identity=development_dataset_identity,
        interval=interval,
    )
    raw = json.dumps(payload, sort_keys=True, separators=(",", ":"), default=str).encode()
    digest = hashlib.sha256(raw).hexdigest()
    return f"{EXECUTION_CONFIGURATION_SCHEMA}:sha256:{digest}"
