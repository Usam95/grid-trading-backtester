"""A signed fixture reconnect must post a REST-only trade before stream delivery resumes."""

from datetime import timedelta
from decimal import Decimal
import hashlib
import hmac
import json
from urllib.parse import parse_qs

from gridlab.accounting.allocation import Account
from gridlab.canonical.events import DomainTime
from gridlab.runtime.testnet import BinanceTestnetCredential
from gridlab.runtime.testnet_campaign_runner import TestnetCampaignRunner as Runner
from gridlab.runtime.testnet_private_api import BinanceSpotTestnetRestApi
from gridlab.runtime.testnet_reconciliation import collect_rest_campaign_overlap
from gridlab.runtime.testnet_transport import (
    RecordedExchange,
    RecordedTestnetTransport,
    RecordedTestnetUserStreamTransport,
    RecordedTestnetWebSocketSession,
)
from gridlab.runtime.testnet_user_stream import (
    BinanceSpotTestnetUserDataStreamClient,
    TestnetUserDataStreamConfig as StreamConfig,
    TestnetUserDataStreamSupervisor as Supervisor,
)
from test_ticket164_testnet_transport import execution_report, order_row, response, rest_trade
from test_ticket168_testnet_shared_admission import NOW
from test_ticket169_testnet_campaign_settlement import _admitted


def test_slow_overlap_samples_hold_between_commits_only(monkeypatch):
    from types import SimpleNamespace

    from gridlab.runtime import testnet_campaign_application as application

    samples = []
    now = [0.0]
    app = SimpleNamespace(
        io=None,
        runner=None,
        opening_cursors={},
        _sample_origin=0.0,
        monotonic=lambda: now[0],
        sample_readiness=samples.append,
        observe=lambda _: samples.append("snapshot"),
        pending_private_overlap=None,
    )

    def overlap(*args, on_settled):
        on_settled(None)
        assert not samples
        now[0] = 0.8
        on_settled(None)
        return SimpleNamespace(
            overlap=SimpleNamespace(account_evidence=None), checkpoint=None, receipts=[]
        )

    monkeypatch.setattr(application, "_overlap", overlap)
    application.CampaignApplication.reconcile(app, on_symbol_complete=lambda: None)
    assert samples == ["account_overlap_in_progress", "snapshot"]
    assert app._settlement_hold_sampled


def test_reconnect_settles_missed_execution_before_releasing_stream(tmp_path):
    path = tmp_path / "gap.sqlite3"
    _, store, journal, proposals, receipts = _admitted(path)
    eth, btc = (
        journal.bind_venue_order(receipts[grid].command.command_id, "123", bound_at=NOW)
        for grid in ("eth-a", "btc-b")
    )
    at = DomainTime(NOW.value + timedelta(seconds=1))
    stamp = int(NOW.value.timestamp() * 1000)

    def reopen():
        return Runner(
            path, campaign_id="campaign-v1", generation_id="generation-v1", clock=lambda: at
        )

    runner = reopen()
    intent = proposals["eth-a"][1]
    price = intent.price.decimal
    size = Decimal("0.001")
    fee = Decimal("0.000001")
    cost = price * size
    peer = store.allocation_projection("campaign-v1", "generation-v1", "btc-b")

    def eth_state():
        return reopen().admission.allocation_projection("campaign-v1", "generation-v1", "eth-a")

    initial = eth_state()
    locked = initial.balance("USDT", Account.RESERVED) + peer.balance("USDT", Account.RESERVED)

    def session(number, trades):
        messages = [{"id": f"sub-{number}", "status": 200, "result": {"subscriptionId": number}}]
        for trade_id in trades:
            count = trade_id - 50
            event = execution_report(
                t=trade_id,
                I=9000 + count,
                E=stamp,
                T=stamp,
                s=eth.symbol,
                c=eth.client_order_id,
                p=str(price),
                q=str(intent.base_quantity.decimal),
                L=str(price),
                l=str(size),
                z=str(size * count),
                Y=str(cost),
                Z=str(cost * count),
                n=str(fee),
                N="ETH",
            )
            messages.append({"subscriptionId": number, "event": event})
        return RecordedTestnetWebSocketSession([json.dumps(m) for m in messages])

    stream = RecordedTestnetUserStreamTransport([session(1, [51]), session(2, [52, 53])])
    credentials = BinanceTestnetCredential("fixture-key", "fixture-secret", "gap-fixture")
    ids = iter(("sub-1", "sub-2"))
    history = []
    client = BinanceSpotTestnetUserDataStreamClient(
        stream,
        credentials,
        config=StreamConfig(receive_poll_seconds=0.1),
        clock=lambda: at if history else NOW,
        request_id=lambda: next(ids),
    )

    def get(endpoint, data):
        return RecordedExchange("GET", "/api/v3/" + endpoint, response=response(200, data))

    orders = [
        order_row(
            symbol=btc.symbol,
            clientOrderId=btc.client_order_id,
            updateTime=stamp,
            origQty=str(proposals["btc-b"][1].base_quantity.decimal),
        ),
        order_row(
            symbol=eth.symbol,
            clientOrderId=eth.client_order_id,
            updateTime=stamp,
            origQty=str(intent.base_quantity.decimal),
            status="PARTIALLY_FILLED",
            executedQty=str(2 * size),
            cummulativeQuoteQty=str(2 * cost),
        ),
    ]
    trades = [
        rest_trade(
            symbol=eth.symbol,
            id=i,
            time=stamp,
            price=str(price),
            qty=str(size),
            quoteQty=str(cost),
            commission=str(fee),
            commissionAsset="ETH",
        )
        for i in (51, 52)
    ]
    account = dict(
        updateTime=stamp,
        balances=[
            dict(asset="USDT", free=str(150 - locked), locked=str(locked - 2 * cost)),
            dict(asset="ETH", free=str(2 * (size - fee)), locked="0"),
        ],
    )
    transport = RecordedTestnetTransport(
        [
            get("openOrders", [orders[0]]),
            get("myTrades", []),
            get("openOrders", [orders[1]]),
            get("myTrades", trades),
            get("account", account),
        ]
    )
    api = BinanceSpotTestnetRestApi(transport, credentials, clock=lambda: at)

    def gap(last_received):
        assert last_received == NOW
        journal.require_account_reconciliation(
            "authenticated_private_stream_gap", recorded_at=last_received
        )
        assert reopen().settlement.requires_reconciliation()
        history.append("held")

    def reconcile(last_received):
        assert last_received == NOW
        assert history == ["held"] and supervisor.gap_open
        overlap = collect_rest_campaign_overlap(
            api,
            symbol_cursors={btc.symbol: None, eth.symbol: 51},
            account_scope_id=runner.account_scope_id,
            generation_id=runner.generation_id,
        )
        assert overlap.complete
        progress = []

        def after_settlement(receipt):
            progress.append(receipt.status)
            assert_balances(len(progress))

        result = runner.reconcile_overlap(overlap, cutoff=at, on_settled=after_settlement)
        assert progress == ["DUPLICATE", "APPLIED"]
        assert [r.status for r in result.receipts] == ["DUPLICATE", "APPLIED"]
        assert result.checkpoint.ready_for_admission
        assert not reopen().settlement.requires_reconciliation()
        assert_balances(2)
        history.append("reconciled")
        return result.checkpoint.ready_for_admission

    def assert_balances(n):
        state = eth_state()
        assert len(state.fills) == n
        assert state.balance("ETH") == n * (size - fee)
        assert state.balance("USDT") == Decimal("60") - n * cost
        assert (
            state.balance("USDT", Account.RESERVED)
            == initial.balance("USDT", Account.RESERVED) - n * cost
        )
        assert store.allocation_projection("campaign-v1", "generation-v1", "btc-b") == peer
        assert state.last_invariants.passed

    supervisor = Supervisor(
        client,
        max_reconnects=1,
        reconnect_initial_seconds=0.01,
        reconnect_max_seconds=0.1,
        on_gap=gap,
        reconcile_overlap=reconcile,
        sleep=lambda _: None,
    )
    iterator = supervisor.frames()

    def ingest(trade_id):
        frame = next(iterator)
        assert frame.event["t"] == trade_id
        if trade_id > 51:
            assert history == ["held", "reconciled"] and not supervisor.gap_open
        [(observation, receipt)] = runner.ingest_private_frames([frame])
        assert observation.execution.trade_id == trade_id
        return receipt.status

    assert ingest(51) == "APPLIED"
    assert_balances(1)
    assert ingest(52) == "DUPLICATE"
    assert history == ["held", "reconciled"] and not supervisor.gap_open
    assert_balances(2)
    assert ingest(53) == "APPLIED"
    assert_balances(3)
    iterator.close()
    assert len(transport.calls) == 5
    for method, _, query, *_ in transport.calls:
        unsigned, signature = query.rsplit("&signature=", 1)
        assert method == "GET"
        assert hmac.compare_digest(
            hmac.new(b"fixture-secret", unsigned.encode("ascii"), hashlib.sha256).hexdigest(),
            signature,
        )
    assert parse_qs(transport.calls[3][2])["fromId"] == ["51"]
