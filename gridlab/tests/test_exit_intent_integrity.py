"""Financial intent integrity at the compatibility entrypoint."""

from dataclasses import replace
from decimal import Decimal
import pytest
import gridlab
from gridlab.core.actions import GridOrderIntent, ReplacementSuppressionIntent
from gridlab.core.models import AccountState
from gridlab.evidence_authority import is_non_qualifying_evidence


def test_public_backtest_distinguishes_inputs_and_retains_paper_boundary():
    spec = {
        "symbol": "ETHUSDT",
        "grid": {"lower": 90, "upper": 110, "levels": 5},
        "data": {"kind": "synthetic", "n": 48, "seed": 7},
    }
    first = gridlab.run_backtest(spec, include_trades=False)
    other = gridlab.run_backtest(dict(spec, data=dict(spec["data"], seed=19)), include_trades=False)
    assert first["benchmarks"] != other["benchmarks"]
    assert is_non_qualifying_evidence({"components": [{"schema": " ENGINEERING-PAPER-run/v2 "}]})
    assert not is_non_qualifying_evidence({"components": [{"schema": "research/v2"}]})


@pytest.mark.parametrize("price", [0, -1, float("nan"), float("inf"), float("-inf"), True])
def test_non_economic_pair_prices_refused(price):
    with pytest.raises(ValueError):
        GridOrderIntent("epoch", "sell", "buy", price, "paired_sell", "origin")


def test_complete_exit_provenance_and_suppression_required():
    sell = GridOrderIntent(
        "epoch", "sell", "buy", 1405.20, "paired_sell", "origin", Decimal("10"), "strategy"
    )
    for changes in (
        dict(rung_id=""),
        dict(origin_order_id=None),
        dict(fixed_quote_principal=None),
        dict(role="invented"),
        dict(fixed_quote_principal=Decimal("NaN")),
        dict(strategy_intent_id=""),
    ):
        with pytest.raises(ValueError):
            replace(sell, **changes)
    with pytest.raises(TypeError):
        replace(sell, fixed_quote_principal=10.0)
    refusal = ReplacementSuppressionIntent(
        "order", "epoch", "decision", "policy", "closed", "retired", "v1", "config", "snapshot", 0
    )
    for changes in (dict(bar_index=-1), dict(causal_order_id=""), dict(snapshot_identity="")):
        with pytest.raises(ValueError):
            replace(refusal, **changes)


def test_open_exposure_uses_total_equity_without_dividing_by_zero():
    account = AccountState(
        cash=10, equity=50, available_cash=4, base_inventory=0.25, last_price=100
    )
    assert account.leverage_used == 0.5
    assert replace(account, equity=0).leverage_used == 0
