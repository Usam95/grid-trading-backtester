"""Ticket 48 evidence contract tests.

These tests intentionally exercise only the Pydantic contract.  Engine and
route tests prove where the values are computed; this module protects cached
v1 evidence compatibility and the missing-versus-zero presentation boundary.
"""

from __future__ import annotations

import pytest
from pydantic import ValidationError

from backend.schemas import (
    GridLabAttributedFeeEvidence,
    GridLabCompletedPairedCycleEvidence,
    GridLabPairedCycleEvidence,
    GridLabRunEvidence,
    GridLabTerminalDispositionEvidence,
)


def test_ticket48_evidence_sections_are_optional_for_cached_v1_evidence() -> None:
    """A pre-Ticket-48 payload remains valid because all new sections are optional."""

    fields = GridLabRunEvidence.model_fields

    assert fields["turnover"].is_required() is False
    assert fields["paired_cycles"].is_required() is False
    assert fields["terminal_disposal"].is_required() is False
    assert fields["posture_evidence"].is_required() is False
    assert fields["turnover"].default is None
    assert fields["paired_cycles"].default is None
    assert fields["terminal_disposal"].default is None
    assert fields["posture_evidence"].default is None


def test_ticket48_computed_zero_cycles_are_not_unavailable() -> None:
    evidence = GridLabPairedCycleEvidence(
        status="computed",
        available=True,
        completed_cycle_count=0,
        completed_cycles=[],
    )

    assert evidence.status == "computed"
    assert evidence.completed_cycle_count == 0
    assert evidence.completed_cycles == []
    assert evidence.unavailable_reason is None


def test_ticket48_cycle_summary_preserves_exact_string_quantities() -> None:
    cycle = GridLabCompletedPairedCycleEvidence(
        cycle_id="cycle-1",
        pair_obligation_id="obligation-1",
        origin_epoch_id="epoch-1",
        lot_id="lot-1",
        acquisition_quote_quantity="12.34000000",
        proceeds_quote_quantity="12.79000000",
        attributable_fees=[
            GridLabAttributedFeeEvidence(asset="USDT", quantity="0.01000000")
        ],
        realized_quote_result="0.44000000",
        replacement_order_id="sell-1",
        fixed_quote_principal="12.34000000",
    )

    assert cycle.model_dump(mode="json")["acquisition_quote_quantity"] == "12.34000000"
    assert (
        cycle.model_dump(mode="json")["attributable_fees"][0]["quantity"]
        == "0.01000000"
    )


def test_ticket48_terminal_disposal_keeps_no_trigger_distinct_from_zero_holdings() -> (
    None
):
    evidence = GridLabTerminalDispositionEvidence(
        terminal_disposal_status="not_triggered",
        final_base_holdings="0",
        final_base_holdings_status="no_remaining_base_holdings",
    )

    assert evidence.terminal_disposal_status == "not_triggered"
    assert evidence.final_base_holdings == "0"
    assert evidence.terminal_disposal_wave_id is None
    assert evidence.disposed_base_quantity is None


@pytest.mark.parametrize(
    "payload",
    [
        {
            "status": "computed",
            "available": False,
            "completed_cycle_count": 0,
            "completed_cycles": [],
        },
        {
            "status": "computed",
            "available": True,
            "completed_cycle_count": 1,
            "completed_cycles": [],
        },
        {"status": "unavailable", "available": False},
        {
            "status": "unavailable",
            "available": False,
            "unavailable_reason": "missing",
            "completed_cycle_count": 0,
            "completed_cycles": [],
        },
    ],
)
def test_ticket48_paired_cycle_schema_rejects_contradictory_states(
    payload: dict[str, object],
) -> None:
    with pytest.raises(ValidationError):
        GridLabPairedCycleEvidence.model_validate(payload)


@pytest.mark.parametrize(
    "payload",
    [
        {
            "terminal_disposal_status": "not_triggered",
            "final_base_holdings": "0",
            "final_base_holdings_status": "no_remaining_base_holdings",
            "terminal_disposal_wave_id": "wave-1",
        },
        {
            "terminal_disposal_status": "not_triggered",
            "final_base_holdings": "1",
            "final_base_holdings_status": "no_remaining_base_holdings",
        },
        {
            "terminal_disposal_status": "disposed",
            "final_base_holdings": "0",
            "final_base_holdings_status": "no_remaining_base_holdings",
        },
        {
            "terminal_disposal_status": "disposed",
            "final_base_holdings": "1",
            "final_base_holdings_status": "retained_base_holdings",
            "terminal_disposal_wave_id": "wave-1",
            "disposed_base_quantity": "1",
            "disposal_quote_proceeds": "10",
        },
    ],
)
def test_ticket48_terminal_schema_rejects_unsupported_disposal_claims(
    payload: dict[str, object],
) -> None:
    with pytest.raises(ValidationError):
        GridLabTerminalDispositionEvidence.model_validate(payload)


@pytest.mark.parametrize(
    ("quantity", "status"),
    [
        ("0", "no_remaining_base_holdings"),
        ("0.0000000000000001", "retained_base_holdings"),
    ],
)
def test_ticket48_terminal_holdings_status_uses_exact_decimal_zero(
    quantity: str,
    status: str,
) -> None:
    evidence = GridLabTerminalDispositionEvidence(
        terminal_disposal_status="not_triggered",
        final_base_holdings=quantity,
        final_base_holdings_status=status,
    )

    assert evidence.final_base_holdings == quantity


def test_ticket48_terminal_disposal_quantities_remain_exact_decimal_strings() -> None:
    evidence = GridLabTerminalDispositionEvidence(
        terminal_disposal_status="disposed",
        final_base_holdings="0",
        final_base_holdings_status="no_remaining_base_holdings",
        terminal_disposal_wave_id="wave-1",
        disposed_base_quantity="0.0000000000000001",
        disposal_quote_proceeds="12.3400000000000001",
    )

    assert evidence.disposed_base_quantity == "0.0000000000000001"
    assert evidence.disposal_quote_proceeds == "12.3400000000000001"
