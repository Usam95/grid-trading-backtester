"""Resolve one ambiguous campaign send using only its durable identity."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Callable, Mapping, Protocol

from gridlab.canonical.events import DomainTime
from gridlab.runtime.contracts import TestnetExecution, TestnetOrderUpdate
from gridlab.runtime.testnet_campaign_dispatch import (
    DispatchState,
    SQLiteTestnetDispatchJournal,
    TestnetDispatchFact,
)
from gridlab.runtime.testnet_reconciliation import (
    TestnetEvidenceConflict,
    TestnetUnknownSubmissionResolution,
    UnknownSubmissionState,
    execution_coverage,
    resolve_ambiguous_submission,
)
from gridlab.runtime.testnet_private_api import BinanceSpotTestnetRestApi, TestnetRestEvidence


class TestnetCampaignSettlementRecoveryPort(Protocol):
    def order_owner(self, command_id: str) -> object | None: ...

    def settle_execution(
        self,
        execution: TestnetExecution,
        *,
        recorded_at: DomainTime,
    ) -> object: ...

    def bind_venue_order(
        self,
        command_id: str,
        venue_order_id: str,
        *,
        bound_at: DomainTime | None = None,
    ) -> object: ...

    def proven_execution(self, execution_identity: str) -> TestnetExecution | None: ...


@dataclass(frozen=True, slots=True)
class TestnetCampaignRecoveryResult:
    command_id: str
    state: DispatchState
    reason: str
    venue_order_id: str | None
    settled_execution_identities: tuple[str, ...]
    fact: TestnetDispatchFact


def resolve_campaign_ambiguous_dispatch(
    *,
    journal: SQLiteTestnetDispatchJournal,
    settlement: TestnetCampaignSettlementRecoveryPort,
    rest_api_for_symbol: Mapping[str, BinanceSpotTestnetRestApi],
    command_id: str,
    account_scope_id: str,
    generation_id: str,
    resolved_at: DomainTime,
    resolver: Callable[..., TestnetUnknownSubmissionResolution] | None = None,
    sleep: Callable[[float], None] = lambda _seconds: None,
    clock: Callable[[], DomainTime] | None = None,
) -> TestnetCampaignRecoveryResult:
    """Reconcile by original client ID; never resubmit or infer rejection.

    An incomplete trade overlap remains AMBIGUOUS even when an order is found.
    Valid trade facts are still durably settled, and binding the native order
    lets the settlement store apply early unmatched-by-venue facts atomically.
    """
    if not isinstance(resolved_at, DomainTime):
        raise TypeError("recovery time must be DomainTime")
    fact = journal.fact(command_id)
    if fact is None or fact.state not in {DispatchState.IN_FLIGHT, DispatchState.AMBIGUOUS}:
        raise ValueError("only an in-flight or ambiguous dispatch can be recovered")
    if fact.account_generation_id != generation_id:
        raise ValueError("dispatch generation differs from requested recovery scope")
    owner = settlement.order_owner(command_id)
    if owner is None:
        raise ValueError("ambiguous command has no durable admission owner")
    owner_scope = getattr(owner, "account_scope_id", None)
    owner_generation = getattr(owner, "generation_id", None)
    owner_symbol = getattr(owner, "symbol", None)
    client_order_id = getattr(owner, "client_order_id", None)
    owner_grid = getattr(owner, "grid_id", None)
    owner_campaign = getattr(owner, "campaign_id", None)
    if (
        owner_scope != account_scope_id
        or owner_generation != generation_id
        or owner_symbol != fact.symbol
        or owner_grid != fact.grid_id
        or owner_campaign != fact.campaign_id
        or not isinstance(client_order_id, str)
        or not client_order_id
    ):
        raise ValueError("dispatch and durable order owner have mismatched campaign scope")
    api = rest_api_for_symbol.get(fact.symbol)
    if api is None:
        raise ValueError("no authenticated REST reader is registered for the owner symbol")

    resolve = resolver or resolve_ambiguous_submission
    resolution = resolve(
        api,
        symbol=fact.symbol,
        client_order_id=client_order_id,
        account_scope_id=account_scope_id,
        generation_id=generation_id,
        received_at=clock or (lambda: resolved_at),
        sleep=sleep,
    )
    if clock is not None:
        resolved_at = max(resolved_at, clock(), key=lambda value: value.value)
    if type(resolution) is not TestnetUnknownSubmissionResolution:
        raise TypeError("campaign recovery requires typed unknown-submission evidence")
    if resolution.state is UnknownSubmissionState.UNRESOLVED:
        reason = resolution.reason or "ambiguous_submission_unresolved"
        updated = _record_ambiguous(journal, command_id, resolved_at, reason, fact.venue_order_id)
        return TestnetCampaignRecoveryResult(
            command_id, DispatchState.AMBIGUOUS, reason, updated.venue_order_id, (), updated
        )
    update = resolution.order_update
    order_evidence = resolution.order_evidence
    if type(update) is not TestnetOrderUpdate or type(order_evidence) is not TestnetRestEvidence:
        raise TypeError("order-found recovery requires typed authenticated REST order evidence")
    if (
        order_evidence.method != "GET"
        or order_evidence.path != "/api/v3/order"
        or order_evidence.status_code != 200
        or order_evidence.received_at.value > resolved_at.value
        or update.received_time.value > resolved_at.value
        or update.account_scope_id != account_scope_id
        or update.generation_id != generation_id
        or update.symbol != fact.symbol
        or update.client_order_id != client_order_id
    ):
        raise TestnetEvidenceConflict(
            "authenticated order evidence does not match the durable command"
        )
    venue_order_id = update.venue_order_id
    if fact.venue_order_id not in (None, venue_order_id):
        raise TestnetEvidenceConflict(
            "recovery native order identity conflicts with dispatch journal"
        )
    if any(type(execution) is not TestnetExecution for execution in resolution.executions):
        raise TypeError("recovery trades must be canonical TestnetExecution facts")
    for execution in resolution.executions:
        if (
            execution.account_scope_id != account_scope_id
            or execution.generation_id != generation_id
            or execution.symbol != fact.symbol
            or execution.venue_order_id != venue_order_id
            or execution.client_order_id not in (None, client_order_id)
            or execution.received_time.value > resolved_at.value
        ):
            raise TestnetEvidenceConflict("recovered trade does not belong to the queried order")
    if any(
        type(evidence) is not TestnetRestEvidence for evidence in resolution.trade_evidence_pages
    ):
        raise TypeError("trade overlap requires typed authenticated REST evidence")
    for evidence in resolution.trade_evidence_pages:
        if (
            evidence.method != "GET"
            or evidence.path != "/api/v3/myTrades"
            or evidence.status_code != 200
            or evidence.received_at.value > resolved_at.value
        ):
            raise TestnetEvidenceConflict("trade overlap contains an invalid REST evidence receipt")

    coverage = execution_coverage(update, resolution.executions)
    cumulative_matches_trades = not (
        coverage.cumulative_ahead_of_trades or coverage.trades_ahead_of_cumulative
    )

    for execution in resolution.executions:
        settlement.settle_execution(execution, recorded_at=resolved_at)
    settlement.bind_venue_order(command_id, venue_order_id, bound_at=resolved_at)
    proven = tuple(
        execution.execution_identity
        for execution in resolution.executions
        if settlement.proven_execution(execution.execution_identity) is not None
    )
    trades_complete = resolution.trade_history_complete is True
    all_trades_applied = len(proven) == len(resolution.executions)
    if trades_complete and cumulative_matches_trades and all_trades_applied:
        journal.record_resolution(
            command_id=command_id,
            state=DispatchState.ACKNOWLEDGED,
            completed_at=resolved_at,
            venue_order_id=venue_order_id,
            reason="authenticated_order_found_and_trade_history_complete",
        )
        state = DispatchState.ACKNOWLEDGED
        reason = "authenticated_order_found_and_trade_history_complete"
    else:
        reason = "order_found_but_trade_history_or_settlement_incomplete"
        journal.record_resolution(
            command_id=command_id,
            state=DispatchState.AMBIGUOUS,
            completed_at=resolved_at,
            venue_order_id=venue_order_id,
            reason=reason,
        )
        state = DispatchState.AMBIGUOUS
    final_fact = journal.fact(command_id)
    assert final_fact is not None
    return TestnetCampaignRecoveryResult(
        command_id, state, reason, venue_order_id, proven, final_fact
    )


def _record_ambiguous(
    journal: SQLiteTestnetDispatchJournal,
    command_id: str,
    at: DomainTime,
    reason: str,
    venue_order_id: str | None,
) -> TestnetDispatchFact:
    journal.record_resolution(
        command_id=command_id,
        state=DispatchState.AMBIGUOUS,
        completed_at=at,
        venue_order_id=venue_order_id,
        reason=reason,
    )
    fact = journal.fact(command_id)
    assert fact is not None
    return fact
