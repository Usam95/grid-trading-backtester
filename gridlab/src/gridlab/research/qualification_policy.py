"""Versioned identities and shared checks for candidate qualification claims."""

from decimal import Decimal
from typing import Literal

QUALIFICATION_POLICY_ID = "candidate-qualification-policy/v1"
QUALIFICATION_TRACKS = frozenset({"symbol_specific", "cross_symbol_generalization"})
DEFAULT_QUALIFICATION_TRACK = "symbol_specific"


def concentration_gate_outcome(
    value: object, expected_gate_id: object
) -> tuple[Literal["PASSED", "FAILED", "MISSING"], str]:
    if not isinstance(value, dict):
        return "MISSING", "concentration is absent from the sealed artifact"
    if not expected_gate_id or value.get("gate_id") != expected_gate_id:
        return "MISSING", "concentration gate identity is missing or unsupported"
    numerator = value.get("numerator")
    denominator = value.get("denominator")
    share = value.get("share")
    reason = value.get("reason")
    invalid_detail = str(
        reason or "positive regime-cell result is insufficient to evaluate concentration"
    )
    if (
        type(numerator) not in (int, float)
        or type(denominator) not in (int, float)
        or type(share) not in (int, float)
    ):
        return "MISSING", invalid_detail
    amounts = tuple(Decimal(str(amount)) for amount in (numerator, denominator, share))
    exact_numerator, exact_denominator, _ = amounts
    if (
        not all(amount.is_finite() for amount in amounts)
        or min(exact_numerator, exact_denominator) <= 0
    ):
        return "MISSING", invalid_detail
    if value.get("accepted_limit") != 0.70:
        return "MISSING", "concentration accepted limit does not match the canonical 70% threshold"
    within_limit = exact_numerator * 100 <= exact_denominator * 70
    status: Literal["PASSED", "FAILED"] = "PASSED" if within_limit else "FAILED"
    if value.get("status") != status or value.get("passed") is not within_limit:
        return "MISSING", "concentration status conflicts with exact numerator and denominator"
    detail = "is within" if within_limit else "exceeds"
    return status, str(
        reason or f"positive regime-cell net-result share {detail} the accepted limit"
    )
