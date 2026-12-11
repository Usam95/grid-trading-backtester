from __future__ import annotations

from datetime import datetime, timezone
from decimal import Decimal
from types import SimpleNamespace

import pytest

from gridlab.canonical.events import DomainTime
from gridlab.runtime.testnet_application import _testnet_unadmitted_stop_report


def _session_without_authorization(
    *, placement_intents: int = 0, interlock: bool = True, account_ready: bool = True
) -> SimpleNamespace:
    budget = SimpleNamespace(
        placement_intents=placement_intents,
        cumulative_submitted_quote_notional=SimpleNamespace(decimal=Decimal("0")),
        open_managed_orders=0,
        stop_reason="operator_stop",
    )
    account = SimpleNamespace(
        ready=account_ready,
        reason=None if account_ready else "testnet_account_snapshot_allocation_divergence",
        snapshot_identity="testnet-reconciled-account",
    )
    status = SimpleNamespace(
        ready=account.ready,
        account_reconciliation=account,
        open_managed_orders=0,
        unresolved_command_ids=(),
    )
    return SimpleNamespace(
        runtime=SimpleNamespace(
            testnet_stop_budget_snapshot=lambda: budget,
            command_states=lambda: (),
            pending_ingress=lambda: (),
            projection=lambda: SimpleNamespace(dispatch_interlock_active=interlock),
            testnet_recovery_status=lambda *, at: status,
        )
    )


@pytest.mark.parametrize("account_ready", [True, False])
def test_unadmitted_stop_uses_account_reconciliation_without_order_authority(
    account_ready: bool,
) -> None:
    at = DomainTime(datetime(2026, 12, 10, tzinfo=timezone.utc))
    result = _testnet_unadmitted_stop_report(
        _session_without_authorization(account_ready=account_ready),
        clock=lambda: at,
        payload={"lifecycle_action": "stop"},
    )
    assert result["lifecycle_action"] == "active-session-stopped"
    assert result["order_actions"] == "none"
    assert result["stop_reconciliation"]["complete"] is account_ready
    assert result["stop_reconciliation"]["open_managed_orders"] == 0


@pytest.mark.parametrize("placement_intents,interlock", [(1, True), (0, False)])
def test_unadmitted_stop_refuses_unsettled_execution_state(
    placement_intents: int, interlock: bool,
) -> None:
    at = DomainTime(datetime(2026, 12, 10, tzinfo=timezone.utc))
    with pytest.raises(RuntimeError, match="unresolved execution state"):
        _testnet_unadmitted_stop_report(
            _session_without_authorization(placement_intents=placement_intents, interlock=interlock),
            clock=lambda: at,
            payload={"lifecycle_action": "stop"},
        )
