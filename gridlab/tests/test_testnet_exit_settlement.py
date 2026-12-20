"""Exercise successor settlement from an immutable, previously stopped ETH grid."""

from contextlib import closing
from datetime import datetime, timedelta
from decimal import Decimal
import json
import sqlite3

import pytest

from gridlab.accounting.allocation import ManagedOrderState, ReservationState
from gridlab.canonical.events import DomainTime
from gridlab.runtime.testnet_exit_restore import ExitReview, restore_exit
from gridlab.runtime.testnet_exit_lineage import journal_path
from gridlab.runtime.testnet_exit_settlement import settle_exit
from gridlab.runtime.testnet_stopped_exit import stopped_exit
from test_ticket167_testnet_symbol_decisions import _rules
from test_testnet_adaptive_application import _exercise
from test_testnet_stopped_exit import _Released


@pytest.fixture
def exit_fixture(tmp_path):
    class Prior(_Released):
        partial = True

    _, source, venue, _ = _exercise(tmp_path, Prior, "1550")
    lot = stopped_exit(source)
    raw = (source / "financial-terminal.json").read_bytes()
    ledger = json.loads(raw)
    at = DomainTime(datetime.fromisoformat(ledger["cutoff"]) + timedelta(seconds=10))
    root = tmp_path / "isolated"
    root.mkdir()
    (root / (lot.account_owner + ".json")).write_text(
        json.dumps(
            dict(
                active=False,
                campaign_id=lot.campaign_id,
                qualified=True,
                readiness_passed=True,
                evidence_directory=str(source.resolve()),
            )
        )
    )
    balances = {a: Decimal(v) for a, v in ledger["observed_account_balances"].items()}
    review = ExitReview(
        owner=lot.account_owner,
        campaign="successor",
        generation="sha256:" + "a" * 64,
        checkpoint="reconciled",
        observed_at=at,
        rules=_rules(lot.symbol, at),
        bid=lot.target - Decimal("0.01"),
        cancelled_order=lot.sell_venue_order_id,
        executed=lot.pair.cumulative_sold_base_quantity,
        balances=balances,
        free_base=lot.quantity,
        open_orders=(),
        stop=False,
    )
    restored = restore_exit(source, root, review, at)
    client = restored.preview.order_intents[0].client_order_id
    before = list(venue.writes)

    def inputs(status, *quantities, venue_id=92001):
        stamp = at.value + timedelta(seconds=1)
        trades = [
            dict(
                symbol=lot.symbol,
                orderId=venue_id,
                id=9900 + i,
                isBuyer=False,
                isMaker=True,
                time=int(stamp.timestamp() * 1000) + i,
                price=str(lot.target),
                qty=str(q),
                quoteQty=str(q * lot.target),
                commissionAsset="USDT",
                commission="0.001",
            )
            for i, q in enumerate(quantities)
        ]
        sold = sum(quantities, Decimal(0))
        order = dict(
            symbol=lot.symbol,
            type="LIMIT_MAKER",
            side="SELL",
            clientOrderId=client,
            orderId=venue_id,
            price=str(lot.target),
            origQty=str(lot.quantity),
            executedQty=str(sold),
            cummulativeQuoteQty=str(sold * lot.target),
            status=status,
        )
        open_orders = [order.copy()] if status in {"NEW", "PARTIALLY_FILLED"} else []
        locked = lot.quantity - sold if open_orders else Decimal(0)
        free = dict(balances)
        free["ETH"] -= sold + locked
        free["USDT"] += sold * lot.target - Decimal("0.001") * len(trades)
        account = dict(venue.account_evidence.body)
        account["balances"] = [
            dict(asset=a, free=str(v), locked=str(locked if a == "ETH" else 0))
            for a, v in free.items()
        ]
        return dict(
            order=order,
            trades=trades,
            account=account,
            open_orders=open_orders,
            at=DomainTime(stamp + timedelta(seconds=10)),
        )

    def settle(**kwargs):
        return settle_exit(source, root, restored, **kwargs)

    yield (
        lot,
        restored,
        inputs,
        settle,
        journal_path(root / (lot.account_owner + ".json"), None, lot),
    )
    assert before == venue.writes
    assert (source / "financial-terminal.json").read_bytes() == raw
    assert stopped_exit(source) == lot


def test_refusal_after_claim_releases_only_the_original_reservation(exit_fixture):
    from types import SimpleNamespace
    from pathlib import Path
    from gridlab.runtime.testnet import TestnetGeneration
    from gridlab.runtime.testnet_campaign_dispatch import authorize_campaign_preview_set
    from gridlab.runtime.testnet_exit_dispatch import (
        restored_campaign_preview,
        dispatch_restored_exit,
    )

    lot, restored, inputs, _, db = exit_fixture
    marker = db.parent / (lot.account_owner + ".json")
    source = Path(json.loads(marker.read_bytes())["evidence_directory"])
    plan = restored_campaign_preview(source, restored, "successor")
    at = restored.preview.previewed_at
    authorization = authorize_campaign_preview_set(
        plan,
        confirmed=True,
        confirmed_preview_set_digest=plan.preview_set_digest,
        operator_id="fixture",
        confirmed_at=at,
        expires_at=restored.preview.expires_at,
    )
    generation = TestnetGeneration(
        schema_version="testnet-credential-generation/v1",
        generation_id=plan.account_generation_id,
        credential_fingerprint="sha256:" + "b" * 64,
        key_vault_version="fixture",
        origin_marker_id="sha256:" + "c" * 64,
        established_at=at,
        predecessor_generation_id=None,
        reset_detected=False,
    )
    io = SimpleNamespace(
        generation=generation,
        clock=lambda: at,
        clock_ready=True,
        account_evidence=SimpleNamespace(body=inputs("NEW")["account"]),
    )

    def stopped():
        with closing(sqlite3.connect(db)) as con:
            return bool(con.execute("SELECT 1 FROM testnet_campaign_dispatch_facts").fetchone())

    result = dispatch_restored_exit(
        source=source,
        owner_root=db.parent,
        restored=restored,
        authorization=authorization,
        io=io,
        rules=_rules(lot.symbol, at).evidence,
        adapter=None,
        stop_requested=stopped,
        placement_guard=lambda *args: True,
    )
    assert result.state.value == "REJECTED" and result.reason.startswith("pre_send_guard_refused")
    final = json.loads(marker.read_bytes())
    assert (
        not final["active"]
        and not final["qualified"]
        and Decimal(final["remaining"]) == lot.quantity
    )
    with closing(sqlite3.connect(db)) as con:
        assert con.execute("SELECT command,fingerprint FROM testnet_exit_refusals").fetchall() == [
            (restored.command.command_id, final["projection"])
        ]


@pytest.mark.parametrize("cancel", [False, True])
def test_restored_sell_settles_only_unique_executions_and_replays(exit_fixture, cancel):
    lot, restored, inputs, settle, db = exit_fixture
    initial = settle(**inputs("NEW"))
    assert not initial.order_authority and not initial.terminal
    assert initial.projection.fingerprint == restored.fingerprint
    q = Decimal("0.002")
    partial = inputs("PARTIALLY_FILLED", q)
    active = settle(**partial)
    assert active.remaining == lot.quantity - q and not active.terminal
    assert active.projection.fee_paid("USDT") == initial.projection.fee_paid("USDT") + Decimal(
        "0.001"
    )
    assert settle(**partial) == active
    with pytest.raises(ValueError):
        settle(**inputs("NEW"))
    with pytest.raises(ValueError):
        settle(**inputs("PARTIALLY_FILLED", q, venue_id=92002))
    terminal = inputs("CANCELED", q) if cancel else inputs("FILLED", q, lot.quantity - q)
    final = settle(**terminal)
    assert final.terminal and not final.order_authority
    assert final.remaining == (lot.quantity - q if cancel else 0)
    assert settle(**terminal) == final
    state = final.projection
    assert (
        state.lot(lot.pair.lot_id).inventory_quantity
        == final.remaining + lot.pair.residual_base_quantity
    )
    assert all(
        r.state is ReservationState.RECONCILED_TERMINAL and not r.quantity
        for r in state.reservations
    )
    if cancel:
        assert state.managed_order(restored.order_id).state is ManagedOrderState.CANCELLED
        assert state.completed_cycles == initial.projection.completed_cycles
    else:
        (cycle,) = [c for c in state.completed_cycles if c.lot_id == lot.pair.lot_id]
        assert state.managed_order(cycle.replacement_order_id).state is ManagedOrderState.SUPPRESSED
        assert state.fee_paid("USDT") == initial.projection.fee_paid("USDT") + Decimal("0.002")
    with pytest.raises(ValueError):
        settle(**partial)
    with closing(sqlite3.connect(db)) as conn, conn:
        conn.execute("UPDATE testnet_exit_settlements SET fingerprint='corrupt'")
    with pytest.raises(ValueError):
        settle(**terminal)


def test_restored_sale_refuses_incomplete_changed_and_foreign_receipts(exit_fixture):
    lot, restored, inputs, settle, db = exit_fixture
    q = Decimal("0.002")

    def reported():
        return inputs("PARTIALLY_FILLED", q)

    for section, key, value in (
        ("order", "clientOrderId", "foreign"),
        ("order", "status", "FILLED"),
        ("order", "origQty", "0.1"),
        ("order", "cummulativeQuoteQty", "0.1"),
        ("account", "uid", 10**12),
        ("trades", "commission", "0.003"),
        ("trades", "isBuyer", True),
        ("trades", "price", "100"),
        ("trades", "orderId", 1),
        ("open_orders", "symbol", "OTHER"),
    ):
        data = reported()
        entry = data[section]
        (entry[0] if isinstance(entry, list) else entry)[key] = value
        with pytest.raises(ValueError):
            settle(**data)
    for field in ("trades", "open_orders"):
        for count in (0, 2):
            data = reported()
            data[field] *= count
            with pytest.raises(ValueError):
                settle(**data)
    good = settle(**reported())
    altered = reported()
    altered["trades"][0]["id"] += 5
    with pytest.raises(ValueError):
        settle(**altered)
    assert settle(**reported()) == good
    assert good.remaining == restored.quantity - q == lot.quantity - q
    with closing(sqlite3.connect(db)) as conn, conn:
        conn.execute("DELETE FROM testnet_exit_trade_owners")
    with pytest.raises(ValueError, match="trade ownership mismatch"):
        settle(**reported())


def test_unfilled_cancellation_releases_only_restored_reservation(exit_fixture):
    lot, restored, inputs, settle, _ = exit_fixture
    initial = settle(**inputs("NEW"))
    terminal = settle(**inputs("CANCELED"))
    assert terminal.terminal and terminal.remaining == lot.quantity
    held = initial.projection.lot(restored.lot).inventory_quantity
    released = terminal.projection.lot(restored.lot).inventory_quantity
    assert released == held + lot.quantity
    assert terminal.projection.balance("ETH") == initial.projection.balance("ETH")
    assert terminal.projection.managed_order(restored.order_id).state is ManagedOrderState.CANCELLED
    assert settle(**inputs("CANCELED")) == terminal
