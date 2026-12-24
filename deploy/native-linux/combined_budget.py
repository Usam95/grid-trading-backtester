"""Fail-closed request and connection budget for a paired local rehearsal.

Paper and public-recorder figures come from their existing runtime policies.
Testnet load and shared-host capacity must be supplied from reviewed evidence;
this module does not claim that a host has been qualified.
"""

from dataclasses import dataclass

from gridlab.runtime.campaign_capture import MAX_SYMBOLS
from gridlab.runtime.contracts import validate_testnet_active_duration_seconds
from gridlab.runtime.paper_campaign_control import MAX_DURATION_MS
from gridlab.runtime.paper_campaign_preflight import required_launch_budgets

PUBLIC_RECORDER_WEIGHT_PER_SYMBOL = 240


@dataclass(frozen=True, slots=True)
class CapacityEvidence:
    """Explicit host capacity evidence supplied by the rehearsal operator."""

    evidence_id: str
    source: str
    request_weight_per_minute: int
    connections: int


def _positive_int(value: object, name: str) -> int:
    if type(value) is not int or value <= 0:
        raise ValueError(f"{name} must be a positive integer")
    return value


def validate_combined_budget(
    *,
    symbols: int,
    paper_duration_ms: int,
    testnet_purpose: str,
    testnet_duration_seconds: int,
    requested_overlap_seconds: int,
    testnet_request_weight_per_minute: int | None,
    testnet_connections: int | None,
    capacity_evidence: CapacityEvidence | None,
) -> dict:
    """Validate requested overlap and combined demand against stated evidence.

    Testnet request and connection demand are intentionally explicit because
    the current Testnet runtime has no single aggregate cap for them. The
    shared host ceiling must come from measured, reviewed evidence.
    """
    if type(symbols) is not int or symbols not in (1, 2, MAX_SYMBOLS):
        raise ValueError("paired campaign requires one, two or five symbols")
    if type(paper_duration_ms) is not int or not 1 <= paper_duration_ms <= MAX_DURATION_MS:
        raise ValueError("Paper duration is outside its supported campaign window")
    validate_testnet_active_duration_seconds(testnet_purpose, testnet_duration_seconds)
    overlap = _positive_int(requested_overlap_seconds, "requested overlap duration")
    if overlap > min(paper_duration_ms // 1000, testnet_duration_seconds):
        raise ValueError("requested overlap exceeds a campaign's approved duration")
    testnet_weight = _positive_int(
        testnet_request_weight_per_minute, "Testnet request weight demand"
    )
    testnet_connection_count = _positive_int(testnet_connections, "Testnet connection demand")
    if capacity_evidence is None:
        raise ValueError("combined capacity evidence is required")
    if not isinstance(capacity_evidence, CapacityEvidence):
        raise ValueError("combined capacity evidence identity and source are required")
    if (not isinstance(capacity_evidence.evidence_id, str)
            or not capacity_evidence.evidence_id.strip()
            or not isinstance(capacity_evidence.source, str)
            or not capacity_evidence.source.strip()):
        raise ValueError("combined capacity evidence identity and source are required")
    host_weight = _positive_int(
        capacity_evidence.request_weight_per_minute, "evidenced host request-weight capacity"
    )
    host_connections = _positive_int(
        capacity_evidence.connections, "evidenced host connection capacity"
    )

    paper = required_launch_budgets(symbols)
    recorder_weight = symbols * PUBLIC_RECORDER_WEIGHT_PER_SYMBOL
    recorder_connections = symbols
    combined_weight = paper.rest_weight_per_minute + testnet_weight + recorder_weight
    combined_connections = paper.connections + testnet_connection_count + recorder_connections
    if combined_weight > host_weight:
        raise ValueError("combined request-weight demand exceeds evidenced host capacity")
    if combined_connections > host_connections:
        raise ValueError("combined connection demand exceeds evidenced host capacity")
    return {
        "requested_overlap_seconds": overlap,
        "symbols": symbols,
        "paper": {"request_weight_per_minute": paper.rest_weight_per_minute,
                  "connections": paper.connections},
        "testnet": {"request_weight_per_minute": testnet_weight,
                    "connections": testnet_connection_count},
        "public_recorder": {"request_weight_per_minute": recorder_weight,
                            "connections": recorder_connections},
        "combined": {"request_weight_per_minute": combined_weight,
                     "connections": combined_connections},
        "capacity_evidence_id": capacity_evidence.evidence_id,
    }
