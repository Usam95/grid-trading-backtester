"""Recovery never borrows a different lot or inherits stopped authority."""

from dataclasses import replace
from datetime import datetime, timedelta
from decimal import Decimal
import json
import sqlite3
from urllib.parse import parse_qs

import pytest

from gridlab.canonical.events import DomainTime
from gridlab.canonical.values import ExactDecimal
from gridlab.runtime.testnet_exit_restore import ExitReview, restore_exit
from gridlab.runtime.testnet_exit_lineage import journal_path
from gridlab.runtime.testnet_stopped_exit import stopped_exit
from test_ticket167_testnet_symbol_decisions import _rules
from test_testnet_adaptive_application import _exercise
from test_testnet_stopped_exit import _Released


def _verify_wire(restored, review, expired, source, root, io, partial):
    lot = stopped_exit(source)
    from gridlab.runtime import testnet as tn
    from gridlab.runtime.testnet_transport import TestnetHttpResponse

    calls = []
    lose_ack = False
    venue_id = 92001

    class Recorder:
        base_url = "https://testnet.binance.vision"

        def request(self, method, path, *, query, api_key):
            assert (method, path) == ("POST", "/api/v3/order")
            params = parse_qs(query)
            calls.append(params)
            if lose_ack:
                raise TimeoutError("fixture lost ACK")
            body = dict(
                symbol=params["symbol"][0],
                orderId=venue_id,
                clientOrderId=params["newClientOrderId"][0],
                status="NEW",
            )
            return TestnetHttpResponse(200, {}, body, json.dumps(body))

    def authorize(plan):
        return tn.TestnetPlanAuthorization.authorize(
            plan,
            operator_id="offline-fixture",
            confirmed_at=plan.previewed_at,
            expires_at=plan.expires_at,
        )

    credential = tn.BinanceTestnetCredential("fixture-key", "fixture-secret", "fixture-version")
    generation = tn.TestnetGeneration(
        schema_version="testnet-credential-generation/v1",
        generation_id=review.generation,
        credential_fingerprint=credential.credential_fingerprint,
        key_vault_version="fixture-version",
        origin_marker_id="sha256:" + "b" * 64,
        established_at=expired.previewed_at,
        predecessor_generation_id=None,
        reset_detected=False,
    )

    def send(plan):
        adapter = tn.BinanceTestnetAdapter(
            transport=Recorder(),
            credential=credential,
            symbol=review.rules.symbol,
            rules=review.rules.evidence,
            generation=generation,
            authorization=authorize(plan),
        )
        return adapter.dispatch(
            restored.command, attempt_number=1, dispatched_at=review.observed_at
        )

    with pytest.raises(tn.TestnetAuthorizationError):
        send(expired)
    assert not calls
    response = send(restored.preview)
    assert response.transmitted and response.ingress_item is not None
    (params,) = calls
    assert params["side"] == ["SELL"] and params["type"] == ["LIMIT_MAKER"]
    assert Decimal(params["quantity"][0]) == restored.quantity
    assert Decimal(params["price"][0]) == restored.price
    assert params["newClientOrderId"] == [restored.preview.order_intents[0].client_order_id]
    from gridlab.runtime.testnet_exit_dispatch import (
        restored_campaign_preview,
        dispatch_restored_exit,
    )
    from gridlab.runtime.testnet_campaign_dispatch import (
        authorize_campaign_preview_set,
        SQLiteTestnetDispatchJournal,
    )

    calls.clear()
    plan = restored_campaign_preview(source, restored, review.campaign)
    auth = authorize_campaign_preview_set(
        plan,
        confirmed=True,
        confirmed_preview_set_digest=plan.preview_set_digest,
        operator_id="fixture",
        confirmed_at=review.observed_at,
        expires_at=restored.preview.expires_at,
    )
    io.generation = generation
    io.clock = lambda: review.observed_at
    adapter = tn.BinanceTestnetAdapter(
        transport=Recorder(),
        credential=credential,
        symbol=review.rules.symbol,
        rules=review.rules.evidence,
        generation=generation,
        authorization=auth.grid_authorization(plan.grids[0].grid_id),
    )
    marker = root / (review.owner + ".json")
    prior = marker.read_bytes()

    def run(stop=False):
        return dispatch_restored_exit(
            source=source,
            owner_root=root,
            restored=restored,
            authorization=auth,
            io=io,
            rules=review.rules.evidence,
            adapter=adapter,
            stop_requested=lambda: stop,
            placement_guard=lambda *a: True,
        )

    with pytest.raises(ValueError, match="gate refused"):
        run(True)
    assert not calls and marker.read_bytes() == prior
    lose_ack = partial
    result = run()
    assert result.state.value == ("AMBIGUOUS" if partial else "ACKNOWLEDGED"), result
    assert len(calls) == 1 and calls[0] == params
    fact = SQLiteTestnetDispatchJournal(journal_path(marker, None, lot)).fact(
        restored.command.command_id
    )
    assert fact.venue_order_id == (None if partial else "92001")
    with pytest.raises(ValueError, match="predecessor"):
        run()
    assert len(calls) == 1
    from gridlab.runtime.testnet_exit_recovery import reconcile_restored_exit
    from types import SimpleNamespace

    def receipt(endpoint, body):
        return SimpleNamespace(
            method="GET",
            status_code=200,
            path="/api/v3/" + endpoint,
            body=body,
            raw_payload=json.dumps(body),
            received_at=io.clock(),
        )

    order = dict(
        symbol=review.rules.symbol,
        side="SELL",
        type="LIMIT_MAKER",
        orderId=92001,
        clientOrderId=params["newClientOrderId"][0],
        origQty=str(restored.quantity),
        price=str(restored.price),
        status="NEW",
        executedQty="0",
        cummulativeQuoteQty="0",
    )
    queries = []

    def query(**kw):
        queries.append(kw)
        return receipt("order", order)

    io.rest.query_order = query
    io.rest.my_trades = lambda **kw: receipt("myTrades", [])
    io.rest.open_orders = lambda: receipt("openOrders", [order] if order["status"] == "NEW" else [])
    account = io.account_evidence.body
    io.rest.account = lambda: receipt("account", account)
    base = next(b for b in account["balances"] if b["asset"] == "ETH")
    free = base["free"]

    def recover():
        return reconcile_restored_exit(owner_root=root, campaign_id=review.campaign, io=io)

    with pytest.raises(ValueError, match="balance mismatch"):
        recover()
    assert json.loads(marker.read_bytes())["active"]
    base.update(free=str(Decimal(free) - restored.quantity), locked=str(restored.quantity))
    opened = recover()
    assert not opened.terminal and opened.remaining == restored.quantity
    assert recover().projection.fingerprint == opened.projection.fingerprint
    assert queries[-1] == dict(symbol=order["symbol"], order_id=92001)
    assert ("orig_client_order_id" in queries[0]) == partial
    client = order["clientOrderId"]
    order.update(status="CANCELED", clientOrderId="unauthorized-cancel")
    with pytest.raises(ValueError, match="cancellation client identity"):
        recover()
    order.update(status="NEW", clientOrderId=client)
    cancelled = []

    def routes(preview, auth, *, generation, cancel_only):
        assert cancel_only and auth.authorization_id == adapter_auth_id and preview == plan

        def cancel(command, **kw):
            cancelled.append(command)
            assert kw["attempt_number"] == len(cancelled)
            if len(cancelled) == 1:
                raise TimeoutError("lost DELETE")
            return SimpleNamespace(reason="venue_cancelled")

        return (SimpleNamespace(adapter=SimpleNamespace(dispatch=cancel)),)

    adapter_auth_id = auth.authorization_id
    io.make_routes = routes
    io.generation = replace(generation, generation_id="sha256:" + "d" * 64)
    with pytest.raises(TimeoutError, match="lost DELETE"):
        reconcile_restored_exit(owner_root=root, campaign_id=review.campaign, io=io, stop=True)
    for _ in range(2):
        waiting = reconcile_restored_exit(
            owner_root=root, campaign_id=review.campaign, io=io, stop=True
        )
        assert not waiting.terminal and json.loads(marker.read_bytes())["active"]
    assert len(cancelled) == 1 and cancelled[0].managed_order_id == restored.order_id
    io.clock = lambda: DomainTime(review.observed_at.value + timedelta(seconds=6))
    assert not recover().terminal
    assert cancelled == [cancelled[0]] * 2
    order.update(status="CANCELED", clientOrderId="venue-cancel-id")
    base.update(free=free, locked="0")
    if partial:
        amount = Decimal("0.001")
        quote = amount * restored.price
        order.update(executedQty=str(amount), cummulativeQuoteQty=str(quote))
        base["free"] = str(Decimal(free) - amount)
        usdt = next(b for b in account["balances"] if b["asset"] == "USDT")
        usdt["free"] = str(Decimal(usdt["free"]) + quote - Decimal("0.001"))
        trade = dict(
            id=9917,
            orderId=92001,
            symbol=order["symbol"],
            isBuyer=False,
            isMaker=True,
            time=int(io.clock().value.timestamp() * 1000) - 1,
            qty=str(amount),
            quoteQty=str(quote),
            price=order["price"],
            commission="0.001",
            commissionAsset="USDT",
        )
        io.rest.my_trades = lambda **kw: receipt("myTrades", [trade])
        with pytest.raises(ValueError, match="unexpected restored exit fee"):
            recover()
        assert json.loads(marker.read_bytes())["active"] is True
    else:
        closed = recover()
        assert closed.terminal and closed.remaining == restored.quantity
        assert not json.loads(marker.read_bytes())["active"]
    assert len(calls) == 1 and len(cancelled) == 2
    with sqlite3.connect(journal_path(marker, None, lot)) as conn:
        assert conn.execute(
            "SELECT result FROM testnet_exit_cancel_attempts ORDER BY attempt"
        ).fetchall() == [("IN_FLIGHT",), ("venue_cancelled",)]
        record = json.loads(
            conn.execute(
                "SELECT evidence FROM testnet_exit_receipts ORDER BY rowid DESC LIMIT 1"
            ).fetchone()[0]
        )
    assert record["unexpected_fee"] == partial
    assert record["client"] == client and record["reported_client"] == "venue-cancel-id"
    assert len(record["receipts"]) == 4
    assert all(r["signed"] and len(r["sha256"]) == 64 for r in record["receipts"])
    from gridlab.runtime.testnet_exit_lineage import previous_exit

    lot = stopped_exit(source)
    closed_marker = json.loads(marker.read_bytes())
    with pytest.raises(ValueError):
        previous_exit(marker, dict(closed_marker, remaining="0"), lot)
    if not partial:
        prior = previous_exit(marker, closed_marker, lot)
        next_time = DomainTime(io.clock().value + timedelta(seconds=5))
        next_review = replace(
            review,
            campaign="next-exit",
            generation=io.generation.generation_id,
            observed_at=next_time,
            rules=_rules(lot.symbol, next_time),
            prior=prior,
        )
        with pytest.raises(ValueError, match="predecessor changed"):
            restore_exit(source, root, replace(next_review, prior=None), next_time)
        rebuilt = restore_exit(source, root, next_review, next_time)
        assert rebuilt.position == closed.projection.processing_position + 1
        assert rebuilt.order_id != restored.order_id and rebuilt.quantity == restored.quantity
        assert rebuilt.preview.order_intents[0].client_order_id != client
        assert journal_path(marker, prior, lot) != journal_path(marker, None, lot)
        assert restore_exit(source, root, next_review, next_time) == rebuilt
        venue_id = 92002
        plan2 = restored_campaign_preview(source, rebuilt, next_review.campaign)
        auth2 = authorize_campaign_preview_set(
            plan2,
            confirmed=True,
            confirmed_preview_set_digest=plan2.preview_set_digest,
            operator_id="fixture",
            confirmed_at=next_time,
            expires_at=rebuilt.preview.expires_at,
        )
        io.clock = lambda: next_time
        adapter2 = tn.BinanceTestnetAdapter(
            transport=Recorder(),
            credential=credential,
            symbol=lot.symbol,
            rules=next_review.rules.evidence,
            generation=io.generation,
            authorization=auth2.grid_authorization(lot.grid_id),
        )
        sent = dispatch_restored_exit(
            source=source,
            owner_root=root,
            restored=rebuilt,
            authorization=auth2,
            io=io,
            rules=next_review.rules.evidence,
            adapter=adapter2,
            stop_requested=lambda: False,
            placement_guard=lambda *a: True,
        )
        assert sent.venue_order_id == "92002" and len(calls) == 2
        order.update(
            orderId=92002,
            clientOrderId=calls[-1]["newClientOrderId"][0],
            status="FILLED",
            executedQty=str(rebuilt.quantity),
            cummulativeQuoteQty=str(rebuilt.quantity * rebuilt.price),
        )
        io.clock = lambda: DomainTime(next_time.value + timedelta(seconds=2))
        trade = dict(
            id=9920,
            orderId=92002,
            symbol=lot.symbol,
            isBuyer=False,
            isMaker=True,
            time=int(io.clock().value.timestamp() * 1000) - 1,
            qty=order["executedQty"],
            quoteQty=order["cummulativeQuoteQty"],
            price=order["price"],
            commission="0",
            commissionAsset="USDT",
        )
        io.rest.my_trades = lambda **kw: receipt("myTrades", [trade])
        base["free"] = str(Decimal(free) - rebuilt.quantity)
        usdt = next(b for b in account["balances"] if b["asset"] == "USDT")
        usdt["free"] = str(Decimal(usdt["free"]) + rebuilt.quantity * rebuilt.price)
        final = reconcile_restored_exit(owner_root=root, campaign_id=next_review.campaign, io=io)
        assert final.status == "FILLED" and final.terminal and not final.remaining
        assert not final.projection.lot(lot.pair.lot_id).inventory_quantity
        from gridlab.runtime.testnet_exit_closeout import replay_filled_exit

        terminal_marker = json.loads(marker.read_bytes())
        state, balances, cursor = replay_filled_exit(marker, terminal_marker, lot.account_owner)
        assert cursor == 9920
        assert state == final.projection
        assert balances["USDT"] == usdt["free"]
        for invalid in (dict(active=True), dict(remaining="1"), dict(projection="bad")):
            with pytest.raises(ValueError):
                replay_filled_exit(marker, dict(terminal_marker, **invalid), lot.account_owner)
        with sqlite3.connect(journal_path(marker, prior, lot)) as con:
            con.execute("UPDATE testnet_exit_response_bodies SET payload=?", (b"[]",))
        with pytest.raises(ValueError):
            replay_filled_exit(marker, terminal_marker, lot.account_owner)
    else:
        with pytest.raises(ValueError):
            previous_exit(marker, closed_marker, lot)


@pytest.mark.parametrize("partial", [False, True])
def test_restore_uses_exact_remaining_claim_once(tmp_path, partial, monkeypatch):
    class Venue(_Released):
        pass

    Venue.partial = partial
    _, source, venue, _ = _exercise(tmp_path, Venue, "1550")
    lot = stopped_exit(source)
    terminal = json.loads((source / "financial-terminal.json").read_bytes())
    at = DomainTime(datetime.fromisoformat(terminal["cutoff"]) + timedelta(seconds=10))
    rules = _rules(lot.symbol, at)
    request = ExitReview(
        owner=lot.account_owner,
        campaign="successor",
        generation="sha256:" + "a" * 64,
        checkpoint="reconciled",
        observed_at=at,
        rules=rules,
        bid=lot.target - Decimal("0.01"),
        cancelled_order=lot.sell_venue_order_id,
        executed=lot.pair.cumulative_sold_base_quantity,
        balances={k: Decimal(v) for k, v in terminal["observed_account_balances"].items()},
        free_base=lot.quantity,
        open_orders=(),
        stop=False,
    )
    before = list(venue.writes)
    root = tmp_path / "isolated"
    db = journal_path(root / (lot.account_owner + ".json"), None, lot)

    def filtered(**changes):
        return replace(request, rules=replace(rules, evidence=replace(rules.evidence, **changes)))

    for invalid in (
        filtered(minimum_notional=ExactDecimal.parse("1000", kind="quote_quantity")),
        filtered(tick_size=ExactDecimal.parse("0.037", kind="price_increment")),
        filtered(step_size=ExactDecimal.parse("0.013", kind="quantity_increment")),
        filtered(symbol_status="HALT"),
        filtered(limit_maker_supported=False),
        filtered(observed_at=DomainTime(at.value - timedelta(seconds=5))),
        replace(request, owner="other"),
        replace(request, generation=lot.generation_id),
        replace(request, stop=True),
        replace(request, open_orders=("unknown",)),
        replace(request, free_base=lot.quantity - Decimal("0.00000001")),
        replace(request, bid=lot.target),
        replace(request, executed=Decimal("100")),
        replace(request, balances={}),
        replace(request, cancelled_order="other"),
        replace(request, observed_at=DomainTime(at.value - timedelta(seconds=6))),
        replace(request, rules=replace(rules, symbol="BTCUSDT")),
    ):
        with pytest.raises(ValueError):
            restore_exit(source, root, invalid, at)
    assert not db.exists()
    with pytest.raises(ValueError, match="missing predecessor"):
        restore_exit(source, root, request, at)
    (root / (lot.account_owner + ".json")).write_text(
        json.dumps(
            dict(
                active=False,
                campaign_id=lot.campaign_id,
                qualified=True,
                readiness_passed=True,
                evidence_directory=str(source.resolve()),
            )
        ),
        encoding="utf-8",
    )
    from types import SimpleNamespace
    from gridlab.runtime import testnet_exit_review as review

    def receipt(endpoint, body):
        return SimpleNamespace(
            method="GET",
            status_code=200,
            path="/api/v3/" + endpoint,
            body=body,
            raw_payload=json.dumps(body),
            received_at=at,
        )

    account = dict(venue.account_evidence.body)
    account["balances"] = [
        dict(asset=k, free=str(v), locked="0") for k, v in request.balances.items()
    ]
    order = dict(
        symbol=lot.symbol,
        side="SELL",
        status="CANCELED",
        type="LIMIT_MAKER",
        orderId=lot.sell_venue_order_id,
        clientOrderId=venue.placement_params[-1]["newClientOrderId"],
        price=str(lot.target),
        origQty=str(lot.pair.paired_base_quantity),
        executedQty=str(request.executed),
        cummulativeQuoteQty=str(lot.pair.proceeds_quote_quantity),
    )
    trades = [
        dict(
            symbol=lot.symbol,
            isBuyer=False,
            orderId=lot.sell_venue_order_id,
            id=e["trade_id"],
            qty=e["base_quantity"],
            quoteQty=e["quote_quantity"],
            commissionAsset=e["fee_asset"],
            commission=e["fee_quantity"],
        )
        for e in terminal["executions"]
        if e["execution_identity"]
        in {
            f["fill_id"]
            for f in terminal["grids"][0]["fills"]
            if f["managed_order_id"] == lot.pair.paired_order_id
        }
    ]
    rest = SimpleNamespace(
        exchange_info=lambda **kw: receipt("exchangeInfo", {}),
        query_order=lambda **kw: receipt("order", order),
        my_trades=lambda **kw: receipt("myTrades", trades),
        account=lambda: receipt("account", account),
        open_orders=lambda: receipt("openOrders", []),
        book_ticker=lambda **kw: receipt(
            "ticker/bookTicker",
            dict(symbol=lot.symbol, bidPrice=str(request.bid), askPrice=str(lot.target)),
        ),
    )
    monkeypatch.setattr(review, "venue_rules_from_exchange_info", lambda *a, **kw: rules.evidence)
    io = SimpleNamespace(
        account_evidence=rest.account(),
        rest=rest,
        clock=lambda: at,
        clock_ready=True,
        generation=SimpleNamespace(reset_detected=False, generation_id=request.generation),
    )

    def collect(stop=False):
        return review.restore_latest_exit(
            io=io, owner_root=root, campaign_id=request.campaign, stop_requested=lambda: stop
        )

    with pytest.raises(ValueError, match="preflight"):
        collect(True)
    order["status"] = "NEW"
    with pytest.raises(ValueError, match="cancelled SELL"):
        collect()
    order["status"] = "CANCELED"
    order["clientOrderId"] = "binance-cancel-id"
    order["orderId"] = "999999"
    with pytest.raises(ValueError, match="cancelled SELL"):
        collect()
    order["orderId"] = lot.sell_venue_order_id
    if partial:
        trade = trades.pop()
        with pytest.raises(ValueError, match="history changed"):
            collect()
        trades.append(trade)
    assert not db.exists()
    collected = collect()
    assert collected.quantity == lot.quantity and not collected.order_authority
    with pytest.raises(ValueError, match="fresh reconciliation"):
        restore_exit(source, root, request, at)
    result = collected
    assert result.quantity == lot.quantity and result.price == lot.target
    assert result.order_id != lot.pair.paired_order_id
    assert result.preview.generation_id == request.generation
    assert result.preview.rung_count == 1
    (terms,) = result.preview.order_intents
    assert terms.side == "SELL" and terms.order_type == "LIMIT_MAKER"
    assert terms.managed_order_id == result.order_id
    assert terms.client_order_id != venue.placement_params[-1]["newClientOrderId"]
    assert terms.quantity.decimal == lot.quantity and terms.price.decimal == lot.target
    assert result.command.command_id != lot.sell_command_id
    assert result.position > 0 and result.obligation == lot.pair.obligation_id
    assert result.lot == lot.pair.lot_id and not result.order_authority
    assert collect() == result
    later = DomainTime(at.value + timedelta(minutes=5))
    with pytest.raises(ValueError):
        restore_exit(source, root, request, later)
    refreshed = replace(
        request, observed_at=later, checkpoint="fresh", rules=_rules(lot.symbol, later)
    )
    replay = restore_exit(source, root, refreshed, later)
    assert replay.position == result.position and replay.fingerprint == result.fingerprint
    assert replay.order_id == result.order_id
    assert replay.preview.preview_digest != result.preview.preview_digest
    assert replay.preview.previewed_at == later
    with pytest.raises(ValueError):
        restore_exit(source, root, request, at)
    with pytest.raises(ValueError):
        restore_exit(source, root, replace(refreshed, campaign="other"), later)
    with sqlite3.connect(db) as connection:
        assert connection.execute("SELECT COUNT(*) FROM testnet_restored_exits").fetchone() == (1,)
        connection.execute("UPDATE testnet_restored_exits SET projection='tampered'")
    with pytest.raises(ValueError):
        restore_exit(source, root, refreshed, later)
    with sqlite3.connect(db) as connection:
        connection.execute("UPDATE testnet_restored_exits SET projection=?", (replay.fingerprint,))
    _verify_wire(replay, refreshed, result.preview, source, root, io, partial)
    assert venue.writes == before
