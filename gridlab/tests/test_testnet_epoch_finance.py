"""Offline transitions in the financial checkpoint payload format."""

from copy import deepcopy

import pytest

from gridlab.runtime.testnet_epoch_finance import validate_transition


def _order(key, side, epoch="old"):
    sell = side == "SELL"
    active = sell or epoch == "new"
    return dict(
        managed_order_id=key,
        command_id=key,
        client_order_id=key,
        venue_order_id=key,
        epoch_id=epoch,
        side=side,
        symbol="BTCUSDT",
        rung_id="1" if sell else "0",
        state="ACTIVE" if active else "FILLED",
        dispatch_state="ACKNOWLEDGED",
        execution_state="VENUE_ACKNOWLEDGED" if active else "FILLED",
        requested_base_quantity="1" if active else "1.01",
        fixed_quote_principal="10",
        cumulative_base_quantity="0" if active else "1.01",
        cumulative_net_base_quantity="0" if active else "1",
        reservations=[
            dict(
                asset="BTC" if sell else "USDT",
                quantity=("1" if sell else "10") if active else "0",
                state="ACTIVE" if active else "RECONCILED_TERMINAL",
            )
        ],
        paired_obligation=dict(
            id="pair",
            lot_id="lot",
            origin_order_id="buy",
            origin_fill_id="f1",
            acquired_base="1.01",
            net_base="1",
            paired_base="1",
            residual_base="0",
            sold_base="0",
            intended_price="11",
            age_seconds=1,
        )
        if sell
        else None,
    )


def _balance(owned, available, reserved):
    return dict(owned=owned, available=available, reserved=reserved, inventory="0", retained="0")


def _report():
    lot = dict(
        lot_id="lot",
        asset="BTC",
        origin_epoch_id="old",
        latest_buy_fill_id="f1",
        paired_order_id="sell",
        paired_order_state="ACTIVE",
        inventory="0",
        retained="0",
        stop_latched=False,
    )
    grid = dict(
        grid_id="btc",
        symbol="BTCUSDT",
        run_id="run",
        allocation_id="a",
        epoch_ids=["old"],
        effective_profile_id="p",
        profile=dict(allocated_quote=dict(value="45")),
        stop_state=dict(status="RUNNING"),
        processing_position=2,
        balances=dict(BTC="1", USDT="35"),
        fees_by_asset=dict(BTC=".01"),
        balance_breakdown=dict(BTC=_balance("1", "0", "1"), USDT=_balance("35", "35", "0")),
        orders=[_order("buy", "BUY"), _order("sell", "SELL")],
        inventory_lots=[lot],
        fills=[],
        completed_cycles=[],
        history_limits={},
    )
    d = dict(
        account_id="account",
        account_scope_id="scope",
        campaign_id="campaign",
        generation_id="g",
        manifest_id="manifest",
        campaign_digest="digest",
        source_revision="rev",
        grids=[grid],
        source_coverage_complete=True,
        report_readiness=dict(consistent=True, status="CONSISTENT"),
        account_stop_state=dict(status="RUNNING"),
        unresolved_execution_ids=[],
        conflict_execution_ids=[],
        quarantined_command_ids=[],
        reconciliation_hold_reasons=[],
        unexplained_native_differences={},
        unsettled_native_deltas={},
        expected_unallocated_balances=dict(BTC="2", USDT="100"),
        observed_account_balances=dict(BTC="3", USDT="135"),
        canonical_account_balances=dict(BTC="3", USDT="135"),
        fees=dict(complete=True, by_asset=dict(BTC=".01")),
        posting_references=[],
        executions=[],
    )
    _fill(d, "buy", "BUY", "1.01", "10", "BTC", ".01")
    _post(d, "sell")
    return d


def _post(d, source):
    g = d["grids"][0]
    d["posting_references"].append(
        dict(
            batch_id="batch" + source,
            allocation_id="a",
            source_event_id=source,
            processing_position=len(d["posting_references"]) + 1,
        )
    )
    g["processing_position"] = len(d["posting_references"])
    for k in ("fills", "orders", "inventory_lots", "completed_cycles"):
        g["history_limits"].update({k + "_total": len(g[k]), k + "_truncated": False})


def _fill(d, order, side, base, quote, asset, fee):
    n = len(d["executions"]) + 1
    key = f"f{n}"
    facts = dict(
        side=side,
        base_quantity=base,
        quote_quantity=quote,
        fee_asset=asset,
        fee_quantity=fee,
        posting_batch_id="batch" + key,
    )
    d["executions"].append(
        dict(execution_identity=key, trade_id=n, status="APPLIED", symbol="BTCUSDT", **facts)
    )
    d["grids"][0]["fills"].append(
        dict(
            fill_id=key,
            managed_order_id=order,
            lot_id="lot",
            epoch_id="old",
            base_asset="BTC",
            quote_asset="USDT",
            **facts,
        )
    )
    _post(d, key)


def _partial(d):
    _fill(d, "sell", "SELL", ".4", "4.4", "USDT", ".01")
    g = d["grids"][0]
    sell = g["orders"][1]
    sell.update(
        state="PARTIALLY_FILLED", cumulative_base_quantity=".4", cumulative_net_base_quantity=".4"
    )
    sell["paired_obligation"]["sold_base"] = ".4"
    sell["reservations"][0]["quantity"] = ".6"
    g["inventory_lots"][0]["paired_order_state"] = "PARTIALLY_FILLED"
    g["balances"] = dict(BTC=".6", USDT="39.39")
    g["balance_breakdown"] = dict(
        BTC=_balance(".6", "0", ".6"), USDT=_balance("39.39", "39.39", "0")
    )
    g["fees_by_asset"]["USDT"] = d["fees"]["by_asset"]["USDT"] = ".01"
    d["canonical_account_balances"] = dict(BTC="2.6", USDT="139.39")
    d["observed_account_balances"] = dict(BTC="2.6", USDT="139.39")


def test_cancellation_only_obligation_must_be_unbound_and_fully_attributed():
    from gridlab.canonical._identity import content_identity
    from gridlab.runtime.testnet_epoch_finance import _audit

    report = _report()
    grid = report["grids"][0]
    buy, sell = grid["orders"]
    buy.update(
        state="PARTIALLY_FILLED",
        execution_state="VENUE_ACKNOWLEDGED",
        requested_base_quantity="2",
        reservations=[dict(asset="USDT", quantity="9", state="ACTIVE")],
    )
    sell.update(
        command_id=None,
        client_order_id=None,
        venue_order_id=None,
        dispatch_state=None,
        reservations=[],
        execution_state="INTERNAL_OBLIGATION",
    )
    pair = sell["paired_obligation"]
    pair.update(
        origin_fill_id=None,
        id=content_identity(
            "cumulative-pair-obligation/v1",
            {
                "run_id": "run",
                "allocation_id": "a",
                "origin_epoch_id": "old",
                "origin_rung_id": "0",
                "origin_order_id": "buy",
            },
        ),
    )
    grid["inventory_lots"][0]["inventory"] = "1"
    grid["balance_breakdown"]["BTC"].update(reserved="0", inventory="1")
    grid["balance_breakdown"]["USDT"].update(available="26", reserved="9")
    _audit(report, cancellation_grid="btc")
    with pytest.raises(ValueError):
        validate_transition(report, report)
    for row, key, wrong in (
        (sell, "venue_order_id", "claimed"),
        (sell, "command_id", "claimed"),
        (sell, "reservations", [dict(asset="BTC", state="ACTIVE", quantity="1")]),
        (pair, "id", "unrelated"),
        (pair, "net_base", "1.01"),
        (pair, "origin_fill_id", "f1"),
        (pair, "sold_base", ".01"),
    ):
        original = row[key]
        row[key] = wrong
        with pytest.raises(ValueError):
            _audit(report, cancellation_grid="btc")
        row[key] = original


def test_partial_old_sell_survives_successor_and_recovery():
    before = _report()
    middle = deepcopy(before)
    _partial(middle)
    validate_transition(before, middle)
    after = deepcopy(middle)
    g = after["grids"][0]
    g["epoch_ids"].append("new")
    g["orders"].append(_order("new-buy", "BUY", "new"))
    g["balance_breakdown"]["USDT"] = _balance("39.39", "29.39", "10")
    _post(after, "new-buy")
    validate_transition(middle, after, grid_id="btc", successor_epoch_id="new")
    with pytest.raises(ValueError):
        validate_transition(middle, after)


@pytest.mark.parametrize(
    "change",
    [
        lambda d, g: g["orders"][1].update(venue_order_id="other"),
        lambda d, g: g["orders"][1]["paired_obligation"].update(id="other"),
        lambda d, g: g["orders"][1]["paired_obligation"].update(intended_price="10"),
        lambda d, g: g["orders"][1]["reservations"][0].update(quantity=".59"),
        lambda d, g: g["orders"][1].update(state="CANCELLED"),
        lambda d, g: g["inventory_lots"][0].update(paired_order_id="buy"),
        lambda d, g: g["fills"][0].update(lot_id="other"),
        lambda d, g: g["history_limits"].update(fills_truncated=True),
        lambda d, g: g["balances"].update(USDT="39.39000001"),
        lambda d, g: d["observed_account_balances"].update(BTC="2.60000001"),
        lambda d, g: d["executions"][1].update(trade_id=1),
        lambda d, g: d["executions"][0].update(trade_id=42),
        lambda d, g: d["executions"][1].update(fee_quantity="0"),
        lambda d, g: d["posting_references"][0].update(source_event_id="unrelated"),
        lambda d, g: d.update(generation_id="other"),
        lambda d, g: d.update(source_coverage_complete=False),
    ],
)
def test_inconsistent_transition_fails_closed(change):
    before = _report()
    after = deepcopy(before)
    _partial(after)
    change(after, after["grids"][0])
    with pytest.raises(ValueError):
        validate_transition(before, after)


def test_obsolete_buy_must_release_quote_before_successor():
    before = _report()
    g = before["grids"][0]
    obsolete = _order("obsolete", "BUY", "new")
    obsolete["epoch_id"] = "old"
    g["orders"].append(obsolete)
    g["balance_breakdown"]["USDT"] = _balance("35", "25", "10")
    _post(before, "obsolete")
    with pytest.raises(ValueError, match="obsolete BUY"):
        validate_transition(before, before)
    after = deepcopy(before)
    grid = after["grids"][0]
    cancelled = grid["orders"][-1]
    cancelled.update(state="CANCELLED", execution_state="CANCELLED")
    cancelled["reservations"][0].update(quantity="0", state="RECONCILED_TERMINAL")
    grid["balance_breakdown"]["USDT"] = _balance("35", "35", "0")
    _post(after, "cancel")
    validate_transition(before, after)
    grid["epoch_ids"].append("new")
    with pytest.raises(ValueError, match="cancellation checkpoint"):
        validate_transition(before, after, successor_epoch_id="new")


def test_other_grid_must_stay_at_same_committed_projection():
    before = _report()
    second = deepcopy(before["grids"][0])
    second.update(
        grid_id="eth",
        symbol="ETHUSDT",
        run_id="run2",
        allocation_id="b",
        projection_fingerprint="prior",
        processing_position=1,
        orders=[],
        fills=[],
        inventory_lots=[],
        fees_by_asset={},
        balances=dict(USDT="45"),
        balance_breakdown=dict(USDT=_balance("45", "45", "0")),
    )
    for k in ("fills", "orders", "inventory_lots"):
        second["history_limits"][k + "_total"] = 0
    before["grids"].append(second)
    before["posting_references"].append(
        dict(allocation_id="b", batch_id="other", processing_position=1)
    )
    for field in ("observed_account_balances", "canonical_account_balances"):
        before[field]["USDT"] = "180"
    after = deepcopy(before)
    validate_transition(before, after, grid_id="btc")
    after["grids"][1]["projection_fingerprint"] = "changed"
    with pytest.raises(ValueError, match="projection_fingerprint"):
        validate_transition(before, after, grid_id="btc")
