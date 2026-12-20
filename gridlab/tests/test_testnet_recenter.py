"""Synthetic negative controls for bounded private Testnet epoch handoffs."""
from datetime import datetime, timezone, timedelta
from decimal import Decimal
import pytest
from gridlab.runtime.testnet_recenter import direction, audit, validate_successor

NOW = datetime(2026, 12, 14, tzinfo=timezone.utc)


@pytest.mark.parametrize("closes,regime,want", [
    (["101", "102"], "TREND_UP", "up"), (["99", "98"], "RANGE_NORMAL", "down"),
    (["99", "98"], "TREND_DOWN", None), (["101", "102"], "UNCERTAIN", None),
    (["101", "99"], "RANGE_NORMAL", None), (["100", "100.01"], "RANGE_NORMAL", None),
])
def test_confirmed_direction(closes, regime, want):
    assert direction("100", closes, regime) == want


def flat():
    order = dict(client_order_id="client", managed_order_id="managed", venue_order_id="venue",
                 command_id="cmd", epoch_id="old", side="BUY", execution_state="CANCELLED",
                 reservations=[dict(state="RECONCILED_TERMINAL", quantity="0")],
                 cumulative_base_quantity="0", requested_base_quantity="1")
    return dict(symbol="ETHUSDT", epoch_ids=["old"], orders=[order], fills=[], inventory_lots=[],
                balances={"USDT": "60"}, profile={"allocated_quote": {"value":"60"}})


def write_transition(path, at, previous=None, symbol="ETHUSDT"):
    import json
    import sqlite3
    from contextlib import closing
    from gridlab.runtime.testnet_recenter import handoff
    grid = flat() | dict(grid_id="diagnostic-eth", symbol=symbol, allocation_id="allocation", run_id="run")
    with closing(sqlite3.connect(path / "campaign.sqlite3")) as db:
        db.execute("""CREATE TABLE IF NOT EXISTS testnet_admission_order_owners
            (command_id PRIMARY KEY, client_order_id, venue_order_id, managed_order_id, epoch_id,
             campaign_id, generation_id, symbol, grid_id, allocation_id, run_id)""")
        db.execute("""INSERT OR REPLACE INTO testnet_admission_order_owners
            VALUES('cmd','client','venue','managed','old',?,'g',?,'diagnostic-eth','allocation','run')""",
                   (path.name, symbol))
        db.execute("""CREATE TABLE IF NOT EXISTS testnet_campaign_executions
            (execution_identity, status, command_id, allocation_id, posting_batch_id, execution_json)""")
        db.execute("CREATE TABLE IF NOT EXISTS testnet_admission_posting_batches (batch_id, allocation_id, batch_json)")
        db.commit()
    decision = dict(epoch_id="old", adaptation="RANGE_NORMAL", recenter=dict(
        eligible=True, closes=["101", "102"], reference="100", closed_at=at.isoformat()))
    status = dict(state="STOPPED", reconciled=True, order_authority=False, readiness_passed=True,
                  reason="deadline", campaign_id=path.name, orders=grid["orders"],
                  strategy={"diagnostic-eth":decision}, predecessor=previous or {})
    preview = dict(epoch_id="old", order_intents=[dict(client_order_id="client", price={"value":"100"})])
    files = {"status":status, "financial-terminal":dict(grids=[grid], executions=[], source_checkpoint_id="cut",
             generation_id="g", campaign_id=path.name),
             "preview":dict(grids=[dict(preview=preview)])}
    for key, body in files.items():
        file = path / (key + ".json")
        original = json.loads(file.read_text()) if file.exists() else {}
        file.write_text(json.dumps(original | body))
    return handoff(path, symbol)


def test_durable_attribution_rejects_reassigned_order(tmp_path):
    import sqlite3
    from contextlib import closing
    from gridlab.runtime.testnet_recenter import handoff
    write_transition(tmp_path, NOW)
    with closing(sqlite3.connect(tmp_path / "campaign.sqlite3")) as db:
        db.execute("UPDATE testnet_admission_order_owners SET venue_order_id='different'")
        db.commit()
    with pytest.raises(ValueError, match="ownership"):
        handoff(tmp_path)


def test_balance_continuity_for_independent_scenario_and_successor():
    from gridlab.runtime.testnet_recenter import check_opening
    expected = {"ETH":"0.01030000", "USDT":"100"}
    rows = [{"asset":"ETH","free":"0.0103","locked":"0"},
            {"asset":"USDT","free":"100.000","locked":"0"}]
    check_opening(expected, rows)
    for changed in (rows[:1], rows + rows, [rows[0] | {"free":"0.01029999"}, rows[1]],
                    [*rows, {"asset":"BTC", "free":"0.00000001", "locked":"0"}]):
        with pytest.raises(ValueError):
            check_opening(expected, changed)


def test_paired_sell_cannot_borrow_equal_sized_lot_or_change_amounts():
    from gridlab.runtime.testnet_recenter import check_pairs
    orders, fills, lots = {}, {}, {}
    for suffix in ("1","2"):
        buy, sell, lot = "buy"+suffix, "sell"+suffix, "lot"+suffix
        orders[buy] = dict(side="BUY", cumulative_base_quantity="1", cumulative_net_base_quantity=".99")
        pair = dict(id="pair"+suffix, lot_id=lot, origin_order_id=buy, origin_fill_id="fill"+buy,
                    acquired_base="1", net_base=".99", paired_base=".99", residual_base="0", sold_base=".99")
        orders[sell] = dict(side="SELL", paired_obligation=pair, requested_base_quantity=".99",
                            cumulative_base_quantity=".99")
        lots[lot] = dict(paired_order_id=sell, inventory="0")
        for key, qty, fee in ((buy,"1",".01"), (sell,".99","0")):
            fills["fill"+key] = dict(managed_order_id=key, lot_id=lot, side=orders[key]["side"],
                                     base_quantity=qty, fee_asset="BTC", fee_quantity=fee)
    check_pairs(orders, fills, lots, "BTC")
    first, second = [orders[key]["paired_obligation"] for key in ("sell1","sell2")]
    for change in (second, {"origin_order_id":"buy2"}, {"origin_fill_id":"fillbuy2"},
                   *({k:"0.001"} for k in ("acquired_base","net_base","paired_base","residual_base","sold_base"))):
        orders["sell1"]["paired_obligation"] = first | change
        with pytest.raises(ValueError):
            check_pairs(orders, fills, lots, "BTC")


def test_stopped_lot_never_funds_new_grid_or_permits_partial_or_unresolved_exit():
    from gridlab.runtime.testnet_recenter import audit, protected_lot
    grid = flat()
    buy = grid["orders"][0]
    buy.update(execution_state="FILLED", cumulative_base_quantity="1", cumulative_net_base_quantity="1")
    pair = dict(id="pair", origin_order_id="managed", origin_fill_id="fill", lot_id="lot",
                acquired_base="1", net_base="1", paired_base="1", residual_base="0", sold_base="0")
    sell = buy | dict(side="SELL", execution_state="CANCELLED", managed_order_id="exit",
                      client_order_id="other", venue_order_id="other", command_id="other",
                      paired_obligation=pair, cumulative_base_quantity="0")
    grid["orders"].append(sell)
    lot = dict(lot_id="lot", inventory="1", retained="0", paired_order_id="exit",
               paired_order_state="CANCELLED", stop_latched=True)
    fill = dict(side="BUY", base_quantity="1", quote_quantity="10", fee_quantity="0",
                fee_asset="ETH", posting_batch_id="p")
    grid.update(inventory_lots=[lot], balances={"ETH":"1","USDT":"50"},
                fills=[dict(**fill, epoch_id="old", fill_id="fill", managed_order_id="managed", lot_id="lot")])
    trades = [dict(**fill, execution_identity="fill", symbol="ETHUSDT", status="APPLIED", trade_id=4)]
    with pytest.raises(ValueError):
        audit(grid, trades)
    assert protected_lot(grid, trades, Decimal("45"))["lot_id"] == "lot"
    with pytest.raises(ValueError):
        protected_lot(grid, trades, Decimal("50.00000001"))
    for obj, key, bad in ((lot,"stop_latched",False), (lot,"inventory","0.99999999"),
                          (sell,"execution_state","PARTIALLY_FILLED"), (pair,"sold_base","0.01"),
                          (sell["reservations"][0],"quantity","0.00000001")):
        original = obj[key]
        obj[key] = bad
        with pytest.raises(ValueError):
            protected_lot(grid, trades, Decimal("45"))
        obj[key] = original


def test_equal_size_buy_swap_cannot_pass_native_execution_ownership(tmp_path):
    import json
    import sqlite3
    from contextlib import closing
    from gridlab.runtime.testnet_recenter import check_attribution

    write_transition(tmp_path, NOW)
    ledger = json.loads((tmp_path / "financial-terminal.json").read_text())
    grid = ledger["grids"][0]
    with closing(sqlite3.connect(tmp_path / "campaign.sqlite3")) as db:
        db.execute("""INSERT INTO testnet_admission_order_owners
            SELECT 'cmd2','client2','venue2','managed2',epoch_id,campaign_id,generation_id,
                   symbol,grid_id,allocation_id,run_id FROM testnet_admission_order_owners""")
        grid["orders"].append(grid["orders"][0] | dict(command_id="cmd2", client_order_id="client2",
                               venue_order_id="venue2", managed_order_id="managed2"))
        for i, order in enumerate(grid["orders"]):
            fid, lot, bid = f"fill{i}", f"lot{i}", f"batch{i}"
            oid = order["managed_order_id"]
            fill = dict(fill_id=fid, managed_order_id=oid, lot_id=lot, posting_batch_id=bid,
                        side="BUY", base_asset="ETH", quote_asset="USDT", fee_asset="ETH",
                        base_quantity="1", quote_quantity="10", fee_quantity="0")
            grid["fills"].append(fill)
            grid["inventory_lots"].append(dict(lot_id=lot, asset="ETH", latest_buy_fill_id=fid, origin_epoch_id="old"))
            ledger["executions"].append(dict(execution_identity=fid, trade_id=i))
            posted = fill | dict(order_id=oid, grid_plan_epoch_id="old")
            for name in ("base_quantity","quote_quantity","fee_quantity"):
                posted[name] = dict(value=fill[name])
            raw = dict(symbol="ETHUSDT", trade_id=i, side="BUY", managed_order_id=None,
                       venue_order_id=order["venue_order_id"], client_order_id=order["client_order_id"],
                       commission_asset="ETH", commission_quantity=posted["fee_quantity"],
                       last_base_quantity=posted["base_quantity"], last_quote_quantity=posted["quote_quantity"])
            db.execute("INSERT INTO testnet_campaign_executions VALUES(?, 'APPLIED', ?, 'allocation', ?, ?)",
                       (fid, order["command_id"], bid, json.dumps(raw)))
            db.execute("INSERT INTO testnet_admission_posting_batches VALUES(?, 'allocation', ?)",
                       (bid, json.dumps(dict(fill_evidence=posted))))
        db.commit()
    check_attribution(tmp_path, ledger)
    a, b = grid["fills"]
    a["managed_order_id"], b["managed_order_id"] = b["managed_order_id"], a["managed_order_id"]
    with pytest.raises(ValueError, match="ownership"):
        check_attribution(tmp_path, ledger)


def test_watch_requires_two_new_contiguous_fresh_closes_after_flat_handoff(tmp_path):
    from gridlab.runtime.testnet_recenter import confirm_move, handoff
    import json
    write_transition(tmp_path, NOW)
    path = tmp_path / "status.json"
    status = json.loads(path.read_text())
    status["strategy"]["diagnostic-eth"]["recenter"]["closes"] = ["100", "100"]
    path.write_text(json.dumps(status))
    with pytest.raises(ValueError, match="confirmed move"):
        handoff(tmp_path)
    pending = handoff(tmp_path, observe=True)
    assert pending["direction"] is None
    now = NOW + timedelta(minutes=3)
    def signal(first=NOW + timedelta(minutes=1), last=NOW + timedelta(minutes=2),
               closes=("101","102"), regime="RANGE_NORMAL", at=now):
        return confirm_move(pending, first, last, closes, regime, at)
    for stop in (signal(first=NOW), signal(last=now), signal(closes=("99","102")),
                 signal(regime="TREND_DOWN"), signal(at=now+timedelta(minutes=6))):
        assert stop is None
    fresh = signal()
    assert fresh["direction"] == "up" and pending["direction"] is None
    validate_successor(fresh, now, "new", "next", Decimal("102"))
    assert signal(closes=("99","98"))["direction"] == "down"


def test_transition_restart_and_repeated_identity(tmp_path):
    from gridlab.runtime.testnet_recenter import handoff
    first = write_transition(tmp_path, NOW)
    assert first == handoff(tmp_path)
    with pytest.raises(ValueError, match="repeated identity"):
        write_transition(tmp_path, NOW, first)
    second = write_transition(tmp_path, NOW, dict(client_ids=["previous"], epochs=["before"]))
    assert second["epochs"] == ["before", "old"]
    with pytest.raises(ValueError, match="limit"):
        write_transition(tmp_path, NOW, dict(client_ids=[], epochs=["a","b"]))


def test_release_requires_order_identity_reconciliation_and_empty_inventory():
    grid = flat()
    assert audit(grid, []) == "old"
    for change in (dict(orders=grid["orders"]*2), dict(balances={"USDT":"59.99999999"}),
                   dict(inventory_lots=[dict(inventory="0.00000001", retained="0")]),
                   dict(balances={"ETH":"0.001", "USDT":"60"})):
        with pytest.raises(ValueError):
            audit(grid | change, [])
    for change in (dict(reservations=[]), dict(venue_order_id=None), dict(execution_state="PARTIALLY_FILLED"),
                   dict(cumulative_base_quantity="0.1"), dict(epoch_id="other")):
        with pytest.raises(ValueError):
            audit(grid | dict(orders=[grid["orders"][0] | change]), [])


def test_fill_during_cancellation_prevents_successor_even_when_terminal():
    grid = flat()
    entry = dict(side="BUY", base_quantity="0.1", quote_quantity="10", fee_quantity="0.01", fee_asset="USDT",
                 posting_batch_id="p")
    fill = dict(**entry, epoch_id="old", fill_id="fill", managed_order_id="managed")
    execution = dict(**entry, execution_identity="fill", symbol="ETHUSDT", status="APPLIED", trade_id=4)
    grid["orders"][0].update(cumulative_base_quantity="0.1")
    grid.update(fills=[fill], balances={"ETH":"0.1","USDT":"49.99"})
    with pytest.raises(ValueError, match="inventory"):
        audit(grid, [execution])
    with pytest.raises(ValueError, match="execution"):
        audit(grid, [execution | dict(fee_quantity="0")])
    with pytest.raises(ValueError):
        audit(grid, [execution, execution])


def test_reopen_must_preserve_freshness_identity_and_direction():
    handoff = dict(at=NOW.isoformat(), direction="up", prior_price="100", epochs=["old"],
                   client_ids=["old-client"])
    validate_successor(handoff, NOW, "new", "new-client", Decimal("101"))
    for time, epoch, client, price in [(NOW + timedelta(seconds=301),"new","c",101),
        (NOW,"old","c",101), (NOW,"new","old-client",101), (NOW,"new","c",99)]:
        with pytest.raises(ValueError):
            validate_successor(handoff, time, epoch, client, Decimal(price))
