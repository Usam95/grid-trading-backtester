from __future__ import annotations

from dataclasses import replace
from datetime import timedelta
from decimal import Decimal

import pytest

from gridlab.accounting.allocation import Account
from gridlab.canonical.events import DomainTime
from gridlab.canonical.values import ExactDecimal
from gridlab.runtime.contracts import TestnetOrderUpdate
from gridlab.runtime.testnet_campaign_dispatch import DispatchState, SQLiteTestnetDispatchJournal
from gridlab.runtime.testnet_campaign_recovery import resolve_campaign_ambiguous_dispatch
from gridlab.runtime.testnet_private_api import TestnetRestEvidence as _RestEvidence
from gridlab.runtime.testnet_reconciliation import (
    TestnetEvidenceConflict as _EvidenceConflict,
    TestnetUnknownSubmissionResolution as _UnknownSubmissionResolution,
    UnknownSubmissionState,
)
from test_ticket169_testnet_campaign_settlement import NOW, _admitted, _execution


def _n(value: str, kind: str = "native_asset_quantity") -> ExactDecimal:
    return ExactDecimal.parse(value, kind=kind)


def _ambiguous_fact(path, command, owner, *, crash_before_send=False) -> SQLiteTestnetDispatchJournal:
    journal = SQLiteTestnetDispatchJournal(path)
    journal.claim(
        command_id=command.command_id, campaign_id=owner.campaign_id,
        account_generation_id=owner.generation_id, grid_id=owner.grid_id, symbol=owner.symbol,
        claimed_at=NOW, transactional_gate=lambda _connection: None,
    )
    if not crash_before_send:
        journal.complete(
            command_id=command.command_id, state=DispatchState.AMBIGUOUS, completed_at=NOW,
            venue_order_id=None, reason="recorded_lost_ack",
        )
    return journal


def test_lost_ack_recovers_by_original_client_id_and_settles_duplicate_once(tmp_path, monkeypatch):
    path = tmp_path / "recovery.sqlite3"
    _manifest, admission, settlement, proposals, receipts = _admitted(path)
    command = receipts["eth-a"].command
    owner = settlement.order_owner(command.command_id)
    intent = proposals["eth-a"][1]
    journal = _ambiguous_fact(path, command, owner)
    api = object()
    execution = replace(
        _execution(
            owner, intent, trade_id=501, quantity=Decimal("0.001"),
            fee_asset="ETH", fee="0.00001", venue_order_id="venue-recovered",
        ),
        client_order_id=None,
    )
    order_update = TestnetOrderUpdate(
        schema_version="testnet-order-update/v1",
        environment="testnet",
        account_scope_id=owner.account_scope_id,
        generation_id=owner.generation_id,
        symbol=owner.symbol,
        client_order_id=owner.client_order_id,
        venue_order_id="venue-recovered",
        execution_type="TRADE",
        order_status="PARTIALLY_FILLED",
        original_base_quantity=_n(format(intent.base_quantity.decimal, "f")),
        cumulative_base_quantity=execution.last_base_quantity,
        cumulative_quote_quantity=execution.last_quote_quantity,
        exchange_update_time=NOW,
        received_time=NOW,
        source_channel="recorded-testnet-rest-order-query",
        source_event_identity="sha256:" + "1" * 64,
        source_payload_sha256="sha256:" + "2" * 64,
    )
    order_receipt = _RestEvidence("GET", "/api/v3/order", {}, "{}", NOW, 200)
    trade_receipt = _RestEvidence("GET", "/api/v3/myTrades", [], "[]", NOW, 200)
    resolution = _UnknownSubmissionResolution(
        state=UnknownSubmissionState.ORDER_FOUND,
        order_update=order_update,
        executions=(execution,),
        query_attempts=1,
        reason="found",
        order_evidence=order_receipt,
        trade_evidence_pages=(trade_receipt,),
        trade_history_complete=True,
    )
    import gridlab.runtime.testnet_campaign_recovery as recovery

    calls = []

    def resolve(_api, **kwargs):
        calls.append(kwargs)
        return resolution

    monkeypatch.setattr(recovery, "resolve_ambiguous_submission", resolve)
    result = resolve_campaign_ambiguous_dispatch(
        journal=journal,
        settlement=settlement,
        rest_api_for_symbol={owner.symbol: api},
        command_id=command.command_id,
        account_scope_id=owner.account_scope_id,
        generation_id=owner.generation_id,
        resolved_at=NOW,
    )
    assert calls[0]["symbol"] == owner.symbol
    assert calls[0]["client_order_id"] == owner.client_order_id
    assert result.state is DispatchState.ACKNOWLEDGED
    assert result.fact.venue_order_id == "venue-recovered"
    assert result.settled_execution_identities == (execution.execution_identity,)
    assert settlement.order_owner(command.command_id).venue_order_id == "venue-recovered"
    assert settlement.proven_execution(execution.execution_identity) is not None
    duplicate = replace(
        execution,
        source_channel="recorded-testnet-rest-my-trades",
        source_event_identity="sha256:" + "3" * 64,
        source_payload_sha256="sha256:" + "4" * 64,
    )
    assert settlement.settle_execution(duplicate, recorded_at=NOW).status == "DUPLICATE"
    assert admission.allocation_projection("campaign-v1", "generation-v1", "eth-a").balance(
        "ETH", Account.INVENTORY
    ) == Decimal("0.00099")


@pytest.mark.parametrize("crash_before_send", [False, True])
def test_not_found_stays_ambiguous_and_generation_mismatch_never_queries(tmp_path, monkeypatch, crash_before_send):
    path = tmp_path / "unresolved.sqlite3"
    _manifest, _admission, settlement, _proposals, receipts = _admitted(path)
    command = receipts["eth-a"].command
    owner = settlement.order_owner(command.command_id)
    journal = _ambiguous_fact(path, command, owner, crash_before_send=crash_before_send)
    import gridlab.runtime.testnet_campaign_recovery as recovery

    called = []

    def not_found(*_args, **_kwargs):
        called.append(True)
        return _UnknownSubmissionResolution(
            UnknownSubmissionState.UNRESOLVED, None, (), 3,
            "bounded_order_queries_returned_not_found",
        )

    monkeypatch.setattr(recovery, "resolve_ambiguous_submission", not_found)
    with pytest.raises(ValueError, match="generation differs"):
        resolve_campaign_ambiguous_dispatch(
            journal=journal, settlement=settlement,
            rest_api_for_symbol={owner.symbol: object()}, command_id=command.command_id,
            account_scope_id=owner.account_scope_id, generation_id="sha256:" + "9" * 64,
            resolved_at=NOW,
        )
    assert called == []
    unresolved = resolve_campaign_ambiguous_dispatch(
        journal=journal, settlement=settlement,
        rest_api_for_symbol={owner.symbol: object()}, command_id=command.command_id,
        account_scope_id=owner.account_scope_id, generation_id=owner.generation_id,
        resolved_at=NOW,
    )
    assert unresolved.state is DispatchState.AMBIGUOUS
    assert unresolved.fact.state is DispatchState.AMBIGUOUS
    assert unresolved.fact.reason == "bounded_order_queries_returned_not_found"
    assert journal.unresolved_for_campaign(owner.campaign_id, owner.generation_id)


def test_cancelled_partial_order_with_missing_trade_detail_stays_ambiguous(
    tmp_path, monkeypatch,
):
    path = tmp_path / "incomplete-trades.sqlite3"
    _manifest, _admission, settlement, proposals, receipts = _admitted(path)
    command = receipts["eth-a"].command
    owner = settlement.order_owner(command.command_id)
    intent = proposals["eth-a"][1]
    journal = _ambiguous_fact(path, command, owner)
    update = TestnetOrderUpdate(
        schema_version="testnet-order-update/v1",
        environment="testnet",
        account_scope_id=owner.account_scope_id,
        generation_id=owner.generation_id,
        symbol=owner.symbol,
        client_order_id=owner.client_order_id,
        venue_order_id="venue-cancelled-partial",
        execution_type="CANCELED",
        order_status="CANCELED",
        original_base_quantity=_n(format(intent.base_quantity.decimal, "f")),
        cumulative_base_quantity=_n("0.001"),
        cumulative_quote_quantity=_n(format(Decimal("0.001") * intent.price.decimal, "f")),
        exchange_update_time=NOW,
        received_time=NOW,
        source_channel="recorded-testnet-rest-order-query",
        source_event_identity="sha256:" + "5" * 64,
        source_payload_sha256="sha256:" + "6" * 64,
    )
    resolution = _UnknownSubmissionResolution(
        state=UnknownSubmissionState.ORDER_FOUND,
        order_update=update,
        executions=(),
        query_attempts=1,
        reason="found_but_trade_page_missing_fill",
        order_evidence=_RestEvidence("GET", "/api/v3/order", {}, "{}", NOW, 200),
        trade_evidence_pages=(_RestEvidence("GET", "/api/v3/myTrades", [], "[]", NOW, 200),),
        trade_history_complete=True,
    )
    import gridlab.runtime.testnet_campaign_recovery as recovery

    monkeypatch.setattr(recovery, "resolve_ambiguous_submission", lambda *_args, **_kwargs: resolution)
    result = resolve_campaign_ambiguous_dispatch(
        journal=journal,
        settlement=settlement,
        rest_api_for_symbol={owner.symbol: object()},
        command_id=command.command_id,
        account_scope_id=owner.account_scope_id,
        generation_id=owner.generation_id,
        resolved_at=NOW,
    )
    assert result.state is DispatchState.AMBIGUOUS
    assert result.fact.venue_order_id == "venue-cancelled-partial"
    assert "incomplete" in result.reason
    assert journal.unresolved_for_campaign(owner.campaign_id, owner.generation_id)


def test_order_observation_after_recovery_cutoff_is_rejected(tmp_path, monkeypatch):
    path = tmp_path / "late-observation.sqlite3"
    _manifest, _admission, settlement, _proposals, receipts = _admitted(path)
    command = receipts["eth-a"].command
    owner = settlement.order_owner(command.command_id)
    journal = _ambiguous_fact(path, command, owner)
    late = DomainTime(NOW.value + timedelta(seconds=1))
    update = TestnetOrderUpdate(
        schema_version="testnet-order-update/v1",
        environment="testnet",
        account_scope_id=owner.account_scope_id,
        generation_id=owner.generation_id,
        symbol=owner.symbol,
        client_order_id=owner.client_order_id,
        venue_order_id="venue-too-late",
        execution_type=None,
        order_status="NEW",
        original_base_quantity=_n("0.01"),
        cumulative_base_quantity=_n("0"),
        cumulative_quote_quantity=_n("0"),
        exchange_update_time=NOW,
        received_time=late,
        source_channel="recorded-testnet-rest-order-query",
        source_event_identity="sha256:" + "7" * 64,
        source_payload_sha256="sha256:" + "8" * 64,
    )
    resolution = _UnknownSubmissionResolution(
        UnknownSubmissionState.ORDER_FOUND,
        update,
        (),
        1,
        "found",
        _RestEvidence("GET", "/api/v3/order", {}, "{}", NOW, 200),
        (),
        True,
    )
    import gridlab.runtime.testnet_campaign_recovery as recovery

    monkeypatch.setattr(recovery, "resolve_ambiguous_submission", lambda *_args, **_kwargs: resolution)
    with pytest.raises(_EvidenceConflict, match="authenticated order evidence"):
        resolve_campaign_ambiguous_dispatch(
            journal=journal,
            settlement=settlement,
            rest_api_for_symbol={owner.symbol: object()},
            command_id=command.command_id,
            account_scope_id=owner.account_scope_id,
            generation_id=owner.generation_id,
            resolved_at=NOW,
        )
    assert journal.fact(command.command_id).state is DispatchState.AMBIGUOUS
    recovered = resolve_campaign_ambiguous_dispatch(
        journal=journal,
        settlement=settlement,
        rest_api_for_symbol={owner.symbol: object()},
        command_id=command.command_id,
        account_scope_id=owner.account_scope_id,
        generation_id=owner.generation_id,
        resolved_at=NOW,
        clock=lambda: late,
    )
    assert recovered.state is DispatchState.ACKNOWLEDGED
    assert recovered.fact.completed_at == late
