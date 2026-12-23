from datetime import datetime, timezone
from decimal import Decimal

from gridlab.accounting.allocation import (
    ManagedOrderState,
    allocation_funding_batch,
    bind_paired_order_batch,
    managed_order_state_batch,
)
from gridlab.canonical.events import DomainTime
from gridlab.canonical.values import ExactDecimal
from gridlab.runtime.paper_campaign_account import PaperCampaignAccount
from gridlab.runtime.paper_campaign_settlement import (
    PaperCampaignExecution,
    cancel_paper_order,
    reserve_follow_on_in_fill,
    reserve_paper_order,
    settle_paper_execution,
)

TIME = DomainTime(datetime(2026, 12, 6, tzinfo=timezone.utc))
RUN, SYMBOL, EPOCH = "run:btc", "BTCUSDT", "epoch:btc"


def exact(value):
    return ExactDecimal.parse(value, kind="native_asset_quantity")


def state(account, symbol=SYMBOL):
    with account._transaction() as (db, _, _, _, runs):
        return account._state(db, symbol, runs[symbol])


def open_buy(tmp_path):
    account = PaperCampaignAccount.create(
        tmp_path / "account.db", "campaign", Decimal("500"), {SYMBOL: RUN}
    )
    return fund_buy(account, SYMBOL, RUN)


def fund_buy(account, symbol, run):
    base = symbol[:-4]
    account.post(
        allocation_funding_batch(
            run_id=run,
            allocation_id=symbol,
            grid_plan_epoch_id=EPOCH,
            source_event_id="fund",
            event_time=TIME,
            processing_position=1,
            assets={"USDT": exact("500")},
        )
    )
    account.post(
        managed_order_state_batch(
            run_id=run,
            allocation_id=symbol,
            grid_plan_epoch_id=EPOCH,
            source_event_id="accept",
            event_time=TIME,
            processing_position=2,
            order_id="buy",
            rung_id="rung:buy",
            side="BUY",
            state=ManagedOrderState.ACTIVE,
            base_asset=base,
            quote_asset="USDT",
            requested_base_quantity=exact("1"),
            fixed_quote_principal=exact("100"),
            paired_rung_id="rung:sell",
            paired_price=exact("110"),
            venue_quantity_step=exact("0.001"),
            venue_minimum_quantity=exact("0.001"),
            lot_id="lot:buy",
        )
    )
    account.post(
        reserve_paper_order(
            allocation=state(account, symbol),
            epoch_id=EPOCH,
            source_event_id="reserve",
            event_time=TIME,
            order_id="buy",
            reservation_id="reservation",
            side="BUY",
            base_asset=base,
            quote_asset="USDT",
            requested_base_quantity=exact("1"),
            fixed_quote_principal=exact("100"),
            fee_asset=base,
            fee_rate=ExactDecimal.parse("0", kind="rate"),
            lot_id="lot:buy",
            origin_epoch_id=EPOCH,
        )
    )
    return account


def test_simultaneous_paired_closes_and_duplicate_delivery(tmp_path):
    from concurrent.futures import ThreadPoolExecutor
    from threading import Barrier

    runs = {SYMBOL: RUN, "ETHUSDT": "run:eth"}
    account = PaperCampaignAccount.create(tmp_path / "both.db", "campaign", Decimal(1000), runs)
    barrier = Barrier(2)
    for symbol, run in runs.items():
        fund_buy(account, symbol, run)
        prior = state(account, symbol)
        fill = settle_paper_execution(allocation=prior, execution=PaperCampaignExecution(
            "buy", "fill:buy", "event:buy", TIME, exact("1"), exact("100"),
            symbol[:-4], exact("0.01"), True,
        ))
        account.post(reserve_follow_on_in_fill(
            allocation=prior, batch=fill, fee_asset="USDT", fee_rate=ExactDecimal.parse("0", kind="rate")
        ))
    assert account.holdings() == {"BTC": Decimal(".99"), "ETH": Decimal(".99"), "USDT": Decimal(800)}

    def close(symbol):
        prior = state(account, symbol)
        order = prior.pair_obligations[0].paired_order_id
        fill = settle_paper_execution(allocation=prior, execution=PaperCampaignExecution(
            order, "fill:sell", "event:sell", TIME, exact("0.99"), exact("108.9"),
            "USDT", exact("0.1089"), True,
        ))
        barrier.wait(timeout=10)
        account.post(fill)
        return len(account.post(fill).completed_cycles)

    with ThreadPoolExecutor(2) as pool:
        assert list(pool.map(close, runs)) == [1, 1]
    assert account.holdings() == {"USDT": Decimal("1017.5822")}
    assert PaperCampaignAccount.recover(account.path, "campaign").holdings() == account.holdings()


def test_partial_then_cancel_preserves_owned_base_and_releases_quote(tmp_path):
    account = open_buy(tmp_path)
    execution = PaperCampaignExecution(
        "buy", "fill:1", "event:1", TIME, exact("0.4"), exact("40"), "BTC", exact("0.004"), False
    )
    batch = settle_paper_execution(allocation=state(account), execution=execution)
    account.post(batch)
    account.post(batch)
    assert state(account).managed_order("buy").state is ManagedOrderState.PARTIALLY_FILLED
    account.post(
        cancel_paper_order(
            allocation=state(account), order_id="buy", source_event_id="cancel", event_time=TIME
        )
    )
    assert state(account).managed_order("buy").state is ManagedOrderState.CANCELLED
    assert account.holdings() == {"USDT": Decimal("460"), "BTC": Decimal("0.396")}
    assert PaperCampaignAccount.recover(account.path, "campaign").holdings() == account.holdings()


def test_full_buy_creates_paired_obligation(tmp_path):
    account = open_buy(tmp_path)
    execution = PaperCampaignExecution(
        "buy", "fill:full", "event:full", TIME, exact("1"), exact("100"), "BTC", exact("0.01"), True
    )
    account.post(settle_paper_execution(allocation=state(account), execution=execution))
    assert state(account).managed_order("buy").state is ManagedOrderState.FILLED
    assert state(account).pair_obligations[0].paired_base_quantity == Decimal("0.99")


def test_paired_sell_partial_then_complete(tmp_path):
    account = open_buy(tmp_path)
    account.post(
        settle_paper_execution(
            allocation=state(account),
            execution=PaperCampaignExecution(
                "buy",
                "fill:buy",
                "event:buy",
                TIME,
                exact("1"),
                exact("100"),
                "BTC",
                exact("0.01"),
                True,
            ),
        )
    )
    pair = state(account).pair_obligations[0]
    account.post(
        bind_paired_order_batch(
            run_id=RUN,
            allocation_id=SYMBOL,
            grid_plan_epoch_id=EPOCH,
            source_event_id="accept:sell",
            event_time=TIME,
            processing_position=state(account).processing_position + 1,
            obligation_id=pair.obligation_id,
            accepted_order_id="sell",
        )
    )
    account.post(
        reserve_paper_order(
            allocation=state(account),
            epoch_id=EPOCH,
            source_event_id="reserve:sell",
            event_time=TIME,
            order_id="sell",
            reservation_id="reserve:sell",
            side="SELL",
            base_asset="BTC",
            quote_asset="USDT",
            requested_base_quantity=exact("0.99"),
            fixed_quote_principal=exact("100"),
            fee_asset="USDT",
            fee_rate=ExactDecimal.parse("0", kind="rate"),
            lot_id=pair.lot_id,
            origin_epoch_id=EPOCH,
        )
    )
    for i, qty, quote, fee, terminal in (
        (1, "0.2", "22", "0.022", False),
        (2, "0.79", "86.9", "0.0869", True),
    ):
        account.post(
            settle_paper_execution(
                allocation=state(account),
                execution=PaperCampaignExecution(
                    "sell",
                    f"fill:sell:{i}",
                    f"event:sell:{i}",
                    TIME,
                    exact(qty),
                    exact(quote),
                    "USDT",
                    exact(fee),
                    terminal,
                ),
            )
        )
    assert state(account).managed_order("sell").state is ManagedOrderState.FILLED
    assert len(state(account).completed_cycles) == 1
    assert account.holdings()["USDT"] == Decimal("508.7911")
    assert PaperCampaignAccount.recover(account.path, "campaign").holdings() == account.holdings()


def test_fill_and_paired_reservation_share_one_batch(tmp_path):
    account = open_buy(tmp_path)
    prior = state(account)
    fill = settle_paper_execution(
        allocation=prior,
        execution=PaperCampaignExecution(
            "buy",
            "fill:buy",
            "event:buy",
            TIME,
            exact("1"),
            exact("100"),
            "BTC",
            exact("0.01"),
            True,
        ),
    )
    combined = reserve_follow_on_in_fill(
        allocation=prior,
        batch=fill,
        fee_asset="USDT",
        fee_rate=ExactDecimal.parse("0", kind="rate"),
    )
    account.post(combined)
    pair = state(account).pair_obligations[0]
    assert any(
        r.order_id == pair.paired_order_id and r.quantity == Decimal("0.99")
        for r in state(account).reservations
    )
    assert PaperCampaignAccount.recover(account.path, "campaign").holdings() == account.holdings()


def test_partial_buy_defers_pair_reservation_until_terminal(tmp_path):
    account = open_buy(tmp_path)
    for qty, quote, fee, terminal in (("0.4", "40", "0.004", False), ("0.6", "60", "0.006", True)):
        prior = state(account)
        fill = settle_paper_execution(
            allocation=prior,
            execution=PaperCampaignExecution(
                "buy",
                "fill:" + qty,
                "event:" + qty,
                TIME,
                exact(qty),
                exact(quote),
                "BTC",
                exact(fee),
                terminal,
            ),
        )
        account.post(
            reserve_follow_on_in_fill(
                allocation=prior,
                batch=fill,
                fee_asset="USDT",
                fee_rate=ExactDecimal.parse("0", kind="rate"),
            )
        )
        pair = state(account).pair_obligations[0]
        assert (
            any(r.order_id == pair.paired_order_id for r in state(account).reservations) is terminal
        )
    assert pair.paired_base_quantity == Decimal("0.99")
