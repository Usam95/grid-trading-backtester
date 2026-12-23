from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from decimal import Decimal
import sqlite3

import pytest

from gridlab.accounting.allocation import allocation_funding_batch, spot_fill_batch
from gridlab.canonical.events import DomainTime
from gridlab.canonical.values import ExactDecimal
from gridlab.runtime.paper_campaign_account import PaperCampaignAccount

NOW = DomainTime(datetime(2026, 1, 1, tzinfo=timezone.utc))


def quantity(value):
    return ExactDecimal.parse(value, kind="native_asset_quantity")


def batch(base, position=1, cost="100"):
    fields = dict(
        run_id="run-" + base,
        allocation_id=base + "USDT",
        grid_plan_epoch_id="epoch-" + base,
        event_time=NOW,
        source_event_id=f"{base}-{position}",
        processing_position=position,
    )
    if position == 1:
        return allocation_funding_batch(**fields, assets={"USDT": quantity(cost)})
    return spot_fill_batch(
        **fields,
        side="BUY",
        base_asset=base,
        quote_asset="USDT",
        base_quantity=quantity("1"),
        quote_quantity=quantity(cost),
        fee_asset="USDT",
        fee_quantity=quantity("0.1"),
        order_id="order",
        fill_id="fill",
        lot_id="lot",
        origin_epoch_id="epoch-" + base,
    )


def account(tmp_path, amount="200"):
    return PaperCampaignAccount.create(
        tmp_path / "paper.db",
        "campaign",
        Decimal(amount),
        {"BTCUSDT": "run-BTC", "ETHUSDT": "run-ETH"},
    )


def test_competing_for_last_allocation(tmp_path):
    store = account(tmp_path, "100")

    def fund(base):
        try:
            store.post(batch(base))
        except ValueError as exc:
            assert "unallocated" in str(exc)
            return False
        return True

    with ThreadPoolExecutor(2) as pool:
        assert sum(pool.map(fund, ("BTC", "ETH"))) == 1
    assert store.holdings() == {"USDT": Decimal("100")}


def test_fees_duplicate_frozen_replay_and_isolation(tmp_path):
    store = account(tmp_path)
    for base in ("BTC", "ETH"):
        store.post(batch(base))
    with pytest.raises(ValueError):
        store.post(batch("BTC", 2, "101"))
    fill = batch("BTC", 2, "80")
    store.post(fill)
    store.post(fill)
    assert store.holdings() == {"BTC": Decimal("1"), "USDT": Decimal("119.9")}
    with pytest.raises(ValueError):
        store.post(batch("BTC", 2, "70"))
    with pytest.raises(ValueError):
        store.post(batch("SOL"))
    recovered = PaperCampaignAccount.recover(tmp_path / "paper.db", "campaign")
    assert recovered.holdings() == store.holdings()
    with pytest.raises(ValueError, match="frozen"):
        store.post(batch("ETH", 2, "50"))


def test_tampered_replay_refused(tmp_path):
    store = account(tmp_path)
    store.post(batch("BTC"))
    with sqlite3.connect(tmp_path / "paper.db") as db:
        db.execute("DELETE FROM paper_postings")
    with pytest.raises(ValueError, match="replay"):
        PaperCampaignAccount.recover(tmp_path / "paper.db", "campaign")


def test_same_fill_repackaged_as_new_event_cannot_charge_twice(tmp_path):
    store = account(tmp_path)
    store.post(batch("BTC"))
    store.post(batch("BTC", 2, "10"))
    with pytest.raises(ValueError, match="fill identity"):
        store.post(batch("BTC", 3, "10"))
    assert store.holdings() == {"BTC": Decimal("1"), "USDT": Decimal("189.9")}


def test_atomic_start_rolls_back_all_grids_on_insufficient_capital(tmp_path):
    store = account(tmp_path, "150")
    with pytest.raises(ValueError, match="unallocated"):
        store.post_many((batch("BTC"), batch("ETH")))
    store.post(batch("ETH"))
    assert store.holdings() == {"USDT": Decimal("150")}
