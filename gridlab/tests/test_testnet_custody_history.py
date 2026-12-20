"""Financial reconstruction checks for the offline account history tool."""

from fractions import Fraction
from decimal import Decimal
from types import SimpleNamespace
from pathlib import Path
from runpy import run_path

import pytest

tool = run_path(str(Path(__file__).resolve().parents[2] / "tools/audit_testnet_custody.py"))
reverse = tool["reverse"]


def test_reconstruct_paired_trade_and_native_fees():
    buy = dict(
        symbol="ETHUSDT",
        trade_id=1,
        side="BUY",
        base_quantity="0.1",
        quote_quantity="10",
        fee_asset="ETH",
        fee_quantity="0.001",
    )
    sell = dict(
        symbol="ETHUSDT",
        trade_id=2,
        side="SELL",
        base_quantity="0.099",
        quote_quantity="11",
        fee_asset="USDT",
        fee_quantity="0.02",
    )
    seen = set()
    closing = {"ETH": Fraction(0), "USDT": Fraction("20.98")}
    assert reverse(closing, [buy, sell], seen) == {"ETH": 0, "USDT": 20}
    assert closing["USDT"] == Fraction("20.98")
    with pytest.raises(ValueError, match="duplicate"):
        reverse(closing, [buy], seen)
    with pytest.raises(ValueError, match="negative"):
        reverse(closing, [buy], set())
    with pytest.raises(ValueError, match="economics"):
        reverse(closing, [dict(sell, fee_quantity="-0.00000001")], set())


def test_intermediate_history_cannot_hide_a_reversal_or_foreign_cutoff():
    check = tool["check_checkpoint"]
    balances = {"ETH": 1, "USDT": 10}
    terminal = dict(
        campaign_id="one",
        manifest_id="m",
        generation_id="g",
        account_scope_id="a",
        cutoff="2026-12-15T12:01:00Z",
        executions=[],
    )
    checkpoint = dict(
        terminal,
        cutoff="2026-12-15T12:00:00Z",
        report_readiness={"consistent": True},
        unexplained_native_differences=[],
        unsettled_native_deltas=[],
        observed_account_balances=balances,
    )
    assert check(checkpoint, terminal, balances, set()) == set()
    with pytest.raises(ValueError, match="identity"):
        check(dict(checkpoint, generation_id="other"), terminal, balances, set())
    with pytest.raises(ValueError, match="balance"):
        check(
            dict(checkpoint, observed_account_balances={"ETH": 1, "USDT": "10.00000001"}),
            terminal,
            balances,
            set(),
        )
    with pytest.raises(ValueError, match="execution"):
        check(checkpoint, terminal, balances, {"missing"})


def test_missing_terminal_is_never_ignored(tmp_path):
    audit = tool["audit"]
    (tmp_path / "run").mkdir()
    (tmp_path / "run/status.json").write_text('{"state":"STOPPED","order_authority":false}')
    with pytest.raises(ValueError, match="terminal"):
        audit(tmp_path)


def test_exit_target_comes_only_from_original_buy_and_matches_any_cancelled_sell():
    target = tool["exit_target"]
    pair = SimpleNamespace(
        origin_rung_id="a",
        paired_rung_id="b",
        origin_order_id="buy",
        lot_id="lot",
        obligation_id="pair",
    )
    price = SimpleNamespace(decimal=Decimal("1451.80000000"))
    buy = SimpleNamespace(paired_price=price, paired_rung_id="b", rung_id="a")
    sell = SimpleNamespace(
        price=price,
        role="paired_sell",
        origin_order_id="buy",
        lot_id="lot",
        paired_obligation_id="pair",
        rung_id="b",
    )
    assert target(pair, buy, None) == target(pair, buy, sell) == "1451.80000000"
    sell.lot_id = "other"
    with pytest.raises(ValueError, match="ownership"):
        target(pair, buy, sell)
    sell.lot_id = pair.lot_id
    sell.price = SimpleNamespace(decimal=Decimal("1451.80000001"))
    with pytest.raises(ValueError, match="target"):
        target(pair, buy, sell)
