from __future__ import annotations

from dataclasses import replace
from datetime import timedelta
import hashlib
import json

import pytest
from gridlab.canonical.events import DomainTime
from gridlab.runtime.isolated import (
    OperatorCommandKind,
    OperatorCommandRequest,
    _decode_testnet_account_state,
)
from gridlab.runtime.testnet import (
    managed_client_order_id,
    testnet_account_marker_from_rest_snapshot,
)

from test_ticket164_testnet_runtime import (
    _RecordedTestnetAdapter,
    _credential,
    _new_update,
    _started_testnet_strategy_runtime,
    digest,
    exact,
)


class _LegacyClientIdAcknowledgementAdapter(_RecordedTestnetAdapter):
    """Record the historical bug where Binance client ID became venue ID."""

    def dispatch(self, command, *, attempt_number, dispatched_at, follow_on_authorization=None):
        from gridlab.canonical.events import CanonicalEvent

        result = super().dispatch(
            command,
            attempt_number=attempt_number,
            dispatched_at=dispatched_at,
            follow_on_authorization=follow_on_authorization,
        )
        assert result.ingress_item is not None
        item = result.ingress_item
        assert item.command_observation is not None
        client_id = managed_client_order_id(command)
        observation = replace(item.command_observation, venue_order_id=client_id)
        payload = dict(item.event.payload)
        payload["venue_order_id"] = client_id
        event = CanonicalEvent.create(
            schema=item.event.schema,
            source=item.event.source,
            source_event_key=item.event.source_event_key,
            source_sequence=item.event.source_sequence,
            event_time=item.event.event_time,
            received_time=item.event.received_time,
            correlation_id=item.event.correlation_id,
            causation_id=item.event.causation_id,
            payload=payload,
        )
        return replace(
            result,
            ingress_item=replace(item, event=event, command_observation=observation),
        )


def _legacy_stopped_order(tmp_path):
    from gridlab.canonical.operator_controls import StopDisposition

    runtime, seed, context, _generation, _safety, intent, _adapter, started_at = (
        _started_testnet_strategy_runtime(
            tmp_path,
            case="terminal-identity-recovery",
            adapter=_LegacyClientIdAcknowledgementAdapter(),
        )
    )
    assert runtime.testnet_order_binding(managed_client_order_id(intent)).venue_order_id == (
        managed_client_order_id(intent)
    )

    stopped_at = DomainTime(started_at.value + timedelta(milliseconds=100))
    request = OperatorCommandRequest(
        schema_version="operator-command-request/v1",
        kind=OperatorCommandKind.OPERATOR_STOP,
        operator_id="ticket164-identity-recovery-test",
        environment="testnet",
        run_id=seed.run_id,
        idempotency_key="ticket164-identity-recovery-test:stop",
        nonce="ticket164-identity-recovery-test:stop-nonce",
        requested_at=stopped_at,
        expires_at=DomainTime(stopped_at.value + timedelta(seconds=30)),
        disposition=StopDisposition.RETAIN_HOLDING,
    )
    admitted = runtime.admit_operator_command(request, admitted_at=stopped_at)
    assert admitted.admitted, admitted.refusal_reason
    confirmed = runtime.confirm_operator_command(
        request.command_id,
        confirmed_at=stopped_at,
    )
    assert confirmed.admitted, confirmed.refusal_reason
    assert runtime.projection().dispatch_interlock_active
    assert runtime.testnet_stop_budget_snapshot().stop_reason == "operator_stop"
    return runtime, seed, context, intent, stopped_at


def _terminal_evidence(runtime, seed, context, intent, observed_at: DomainTime):
    client_id = managed_client_order_id(intent)
    quantity = exact(format(intent.quantity.decimal, "f"), "native_asset_quantity")
    exchange_time = DomainTime(observed_at.value - timedelta(milliseconds=20))
    received_at = DomainTime(observed_at.value - timedelta(milliseconds=10))
    base = _new_update(
        seed=seed,
        generation_id=context.generation_id,
        account_scope_id=context.account_scope_id,
        client_order_id=client_id,
        original=quantity,
        status="CANCELED",
        cumulative_base=exact("0"),
        cumulative_quote=exact("0"),
        event_time=exchange_time,
        source_key="ticket164:identity-recovery:client-query",
        venue_order_id="1995199",
    )
    order_by_client = replace(
        base,
        received_time=received_at,
        source_channel="binance-testnet-rest-order-query",
        source_event_identity="ticket164:identity-recovery:orig-client-id",
        source_payload_sha256=digest("terminal-order-response"),
    )
    order_by_native = replace(
        order_by_client,
        source_event_identity="ticket164:identity-recovery:native-order-id",
    )

    with runtime._connect() as connection:
        row = connection.execute(
            "SELECT state_json FROM runtime_testnet_account_states "
            "WHERE observation_kind = 'account_snapshot' ORDER BY rowid ASC LIMIT 1"
        ).fetchone()
    assert row is not None
    prior_account = _decode_testnet_account_state(json.loads(str(row[0])))
    update_time_ms = int(observed_at.value.timestamp() * 1000)
    account_payload = {
        "accountType": "SPOT",
        "updateTime": update_time_ms,
        "balances": [
            {
                "asset": balance.asset,
                "free": format(balance.free.decimal, "f"),
                "locked": format(balance.locked.decimal, "f"),
            }
            for balance in prior_account.balances
        ],
    }
    raw_account = json.dumps(account_payload, separators=(",", ":"))
    account_state = replace(
        prior_account,
        exchange_update_time=DomainTime(observed_at.value - timedelta(milliseconds=1)),
        received_time=observed_at,
        source_event_identity="ticket164:identity-recovery:terminal-account",
        source_payload_sha256="sha256:" + hashlib.sha256(raw_account.encode("utf-8")).hexdigest(),
    )
    marker = testnet_account_marker_from_rest_snapshot(account_payload, ())
    return order_by_client, order_by_native, account_state, marker


def test_ticket164_terminal_identity_recovery_is_audited_conflict_safe_and_idempotent(
    tmp_path,
) -> None:
    runtime, seed, context, intent, stopped_at = _legacy_stopped_order(tmp_path)
    observed_at = DomainTime(stopped_at.value + timedelta(seconds=1))
    order_by_client, order_by_native, account_state, marker = _terminal_evidence(
        runtime, seed, context, intent, observed_at
    )
    recovery_args = {
        "credential": _credential(),
        "order_by_client": order_by_client,
        "order_by_native": order_by_native,
        "side": intent.side,
        "price": intent.price.decimal,
        "empty_trades_sha256": hashlib.sha256(b"[]").hexdigest(),
        "account_state": account_state,
        "account_marker": marker,
        "operator_id": "ticket164-identity-recovery-test",
    }

    conflicting_native = replace(order_by_native, venue_order_id="1995200")
    with pytest.raises(ValueError, match="matching unfilled terminal evidence"):
        runtime.recover_testnet_terminal_identity(
            **{**recovery_args, "order_by_native": conflicting_native}
        )
    assert runtime.testnet_order_binding(managed_client_order_id(intent)).venue_order_id == (
        managed_client_order_id(intent)
    )
    with runtime._connect() as connection:
        assert connection.execute(
            "SELECT COUNT(*) FROM runtime_testnet_order_identity_recoveries"
        ).fetchone() == (0,)

    released = runtime.recover_testnet_terminal_identity(**recovery_args)
    assert released["applied"] is True
    assert released["old_venue_order_id"] == managed_client_order_id(intent)
    assert released["venue_order_id"] == "1995199"
    assert released["terminal_status"] == "CANCELED"
    assert released["empty_trades_sha256"] == hashlib.sha256(b"[]").hexdigest()
    assert runtime.testnet_order_binding(managed_client_order_id(intent)).venue_order_id == "1995199"
    assert runtime.testnet_recovery_status(at=observed_at).open_managed_orders == 0
    assert runtime.testnet_recovery_status(at=observed_at).ready is True
    assert runtime.projection().dispatch_interlock_active
    assert runtime.testnet_stop_budget_snapshot().stop_reason == "operator_stop"

    repeated = runtime.recover_testnet_terminal_identity(**recovery_args)
    assert repeated["applied"] is False
    assert repeated["recovery_identity"] == released["recovery_identity"]
    with runtime._connect() as connection:
        assert connection.execute(
            "SELECT COUNT(*) FROM runtime_testnet_order_identity_recoveries"
        ).fetchone() == (1,)
