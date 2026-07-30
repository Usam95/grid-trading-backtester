from __future__ import annotations

from datetime import date, datetime, timedelta, timezone
from decimal import Decimal

import pytest

from gridlab.canonical.event_replay import (
    EventReplayPolicy,
    RestingLimitOrder,
    compare_development_fidelity,
    replay_individual_trades,
)
from gridlab.data.binance_high_frequency import (
    ArchiveEvidence,
    build_high_frequency_manifest,
    cross_check_one_second_candles,
    derive_thirty_second_diagnostics,
    normalize_individual_trades,
    normalize_one_second_candles,
    probe_high_frequency_coverage,
)


UTC = timezone.utc
START = datetime(2026, 1, 1, tzinfo=UTC)


def test_coverage_probe_records_only_observed_native_archives() -> None:
    coverage = probe_high_frequency_coverage(
        "BTCEUR",
        (
            ArchiveEvidence("klines_1s", date(2026, 1, 2), "a" * 64, 100),
            ArchiveEvidence("klines_1s", date(2026, 1, 4), "b" * 64, 120),
            ArchiveEvidence("trades", date(2026, 1, 3), "c" * 64, 200),
        ),
    )

    assert coverage["klines_1s"].available_dates == (
        date(2026, 1, 2),
        date(2026, 1, 4),
    )
    assert coverage["klines_1s"].missing_dates == (date(2026, 1, 3),)
    assert coverage["trades"].first_available == date(2026, 1, 3)
    assert "30s" not in coverage

    with pytest.raises(ValueError, match="native 30s"):
        probe_high_frequency_coverage(
            "BTCEUR",
            (ArchiveEvidence("klines_30s", date(2026, 1, 1), "d" * 64, 1),),
        )


def test_source_exact_trade_normalization_orders_by_time_then_trade_id() -> None:
    rows = [
        ["11", "99.90", "0.20", "19.980", "1767225600001", "true", "true"],
        ["10", "100.00", "0.10", "10.000", "1767225600001", "false", "true"],
    ]

    trades = normalize_individual_trades(rows, source_sha256="a" * 64)

    assert [trade.trade_id for trade in trades] == [10, 11]
    assert trades[0].price == Decimal("100.00")
    assert trades[0].quantity == Decimal("0.10")
    assert trades[0].quote_quantity == Decimal("10.000")
    assert trades[0].buyer_is_maker is False
    assert trades[0].source_row == 2

    with pytest.raises(ValueError, match="duplicate trade id"):
        normalize_individual_trades(rows + [rows[0]], source_sha256="a" * 64)


def test_one_second_candles_validate_native_coverage_without_fill_authority() -> None:
    rows = [
        [
            "1767225600000",
            "100.00",
            "101.00",
            "99.00",
            "100.50",
            "2.0",
            "1767225600999",
            "200.5",
            "4",
            "1.2",
            "120.3",
            "0",
        ],
        [
            "1767225601000",
            "100.50",
            "100.75",
            "100.25",
            "100.40",
            "1.0",
            "1767225601999",
            "100.4",
            "2",
            "0.4",
            "40.16",
            "0",
        ],
    ]

    candles = normalize_one_second_candles(rows, source_sha256="b" * 64)
    diagnostic = derive_thirty_second_diagnostics(candles, parent_dataset_id="parent")

    assert candles[0].interval == timedelta(seconds=1)
    assert candles[0].fill_authority is False
    assert diagnostic.parent_dataset_id == "parent"
    assert diagnostic.native is False
    assert diagnostic.promotion_eligible is False


def test_high_frequency_manifest_cross_checks_trades_without_candle_fill_authority() -> None:
    candles = normalize_one_second_candles(
        [
            [
                "1767225600000",
                "99.00",
                "101.00",
                "99.00",
                "101.00",
                "0.30",
                "1767225600999",
                "29.90",
                "2",
                "0.20",
                "20.00",
                "0",
            ]
        ],
        source_sha256="b" * 64,
    )
    trades = normalize_individual_trades(
        [
            ["1", "99.00", "0.10", "9.90", "1767225600000", "true", "true"],
            ["2", "101.00", "0.20", "20.00", "1767225600500", "false", "true"],
        ],
        source_sha256="c" * 64,
    )
    coverage = probe_high_frequency_coverage(
        "BTCEUR",
        (
            ArchiveEvidence("klines_1s", date(2026, 1, 1), "b" * 64, 100),
            ArchiveEvidence("trades", date(2026, 1, 1), "c" * 64, 200),
        ),
    )

    check = cross_check_one_second_candles(candles, trades)
    manifest = build_high_frequency_manifest(
        "BTCEUR",
        coverage=coverage,
        candles=candles,
        trades=trades,
    )

    assert check.passed is True
    assert check.checked_candles == 1
    assert manifest.quality_approved is True
    assert manifest.candle_fill_authority is False
    assert manifest.trade_fill_authority is True
    assert manifest.dataset_id.startswith("sha256:")


def test_event_replay_requires_resting_trade_through_and_maker_side() -> None:
    trades = normalize_individual_trades(
        [
            ["1", "100.00", "1.0", "100.0", "1767225601000", "true", "true"],
            ["2", "99.99", "1.0", "99.99", "1767225602000", "false", "true"],
            ["3", "99.98", "1.0", "99.98", "1767225603000", "true", "true"],
        ],
        source_sha256="c" * 64,
    )
    orders = (
        RestingLimitOrder.create(
            "buy",
            "BUY",
            "100.00",
            "0.10",
            acknowledged_at=START + timedelta(milliseconds=500),
        ),
        RestingLimitOrder.create(
            "late",
            "BUY",
            "100.00",
            "0.10",
            acknowledged_at=START + timedelta(seconds=4),
        ),
    )

    result = replay_individual_trades(
        orders,
        trades,
        EventReplayPolicy.create(participation="0.05", queue_ahead="0"),
        closed_at=START + timedelta(seconds=3),
    )

    assert result.orders["buy"].cumulative_filled == Decimal("0.05")
    assert result.orders["buy"].remaining == Decimal("0.05")
    assert result.orders["late"].cumulative_filled == Decimal("0")
    assert [item.classification for item in result.trade_evidence] == [
        "AT_PRICE_NO_QUEUE_PROOF",
        "MAKER_SIDE_MISMATCH",
        "PARTIAL_FILL",
    ]


def test_trade_volume_is_shared_non_reusable_and_queue_is_depleted_first() -> None:
    trades = normalize_individual_trades(
        [["1", "99.00", "2.0", "198.0", "1767225601000", "true", "true"]],
        source_sha256="d" * 64,
    )
    orders = (
        RestingLimitOrder.create("a", "BUY", "100", "0.06", acknowledged_at=START),
        RestingLimitOrder.create("b", "BUY", "100", "0.06", acknowledged_at=START),
    )

    result = replay_individual_trades(
        orders,
        trades,
        EventReplayPolicy.create(participation="0.05", queue_ahead="0.02"),
        closed_at=START + timedelta(seconds=2),
    )

    assert result.orders["a"].cumulative_filled == Decimal("0.06")
    assert result.orders["b"].cumulative_filled == Decimal("0")
    assert result.consumed_trade_volume[1] == Decimal("0.10")
    assert sum(item.cumulative_filled for item in result.orders.values()) == Decimal("0.06")


def test_closed_boundary_and_development_parity_are_explicit() -> None:
    trades = normalize_individual_trades(
        [
            ["1", "99", "1", "99", "1767225601000", "true", "true"],
            ["2", "98", "1", "98", "1767225603000", "true", "true"],
        ],
        source_sha256="e" * 64,
    )
    result = replay_individual_trades(
        (RestingLimitOrder.create("a", "BUY", "100", "1", acknowledged_at=START),),
        trades,
        EventReplayPolicy.create(participation="0.05", queue_ahead="0"),
        closed_at=START + timedelta(seconds=2),
    )
    report = compare_development_fidelity(
        minute={
            "return": Decimal("0.05"),
            "max_drawdown": Decimal("-0.02"),
            "fills": 10,
            "cycles": 4,
            "ending_inventory": Decimal("0.1"),
            "cost": Decimal("1.0"),
            "decisions": 3,
        },
        event={
            "return": Decimal("0.045"),
            "max_drawdown": Decimal("-0.025"),
            "fills": 8,
            "cycles": 3,
            "ending_inventory": Decimal("0.12"),
            "cost": Decimal("1.2"),
            "decisions": 3,
        },
        minute_dataset_id="minute",
        event_dataset_id="event",
    )

    assert result.closed_at == START + timedelta(seconds=2)
    assert result.excluded_trade_ids == (2,)
    assert report.development_only is True
    assert report.holdout_exposed is False
    assert set(report.differences) == {
        "return",
        "max_drawdown",
        "fills",
        "cycles",
        "ending_inventory",
        "cost",
        "decisions",
    }


@pytest.mark.parametrize(
    "factory",
    [
        lambda: EventReplayPolicy("wrong", Decimal("0.05"), Decimal("0")),
        lambda: EventReplayPolicy.create(participation="0", queue_ahead="0"),
        lambda: EventReplayPolicy.create(participation="0.051", queue_ahead="0"),
        lambda: EventReplayPolicy("promotion-fill-policy/v1", Decimal("0.05"), Decimal("-1")),
        lambda: EventReplayPolicy(
            "promotion-fill-policy/v1",
            Decimal("0.05"),
            Decimal("0"),
            strict_trade_through=False,
        ),
        lambda: EventReplayPolicy.create(participation="invalid", queue_ahead="0"),
    ],
)
def test_event_replay_policy_fails_closed(factory) -> None:
    with pytest.raises(ValueError):
        factory()


@pytest.mark.parametrize(
    "factory",
    [
        lambda: RestingLimitOrder.create("", "BUY", "100", "1", acknowledged_at=START),
        lambda: RestingLimitOrder.create("a", "HOLD", "100", "1", acknowledged_at=START),
        lambda: RestingLimitOrder.create("a", "BUY", "0", "1", acknowledged_at=START),
        lambda: RestingLimitOrder("a", "BUY", Decimal("0"), Decimal("1"), START),
        lambda: RestingLimitOrder.create(
            "a", "BUY", "100", "1", acknowledged_at=START, acknowledgement_sequence=-1
        ),
        lambda: RestingLimitOrder.create(
            "a", "BUY", "100", "1", acknowledged_at=datetime(2026, 1, 1)
        ),
    ],
)
def test_resting_order_contract_fails_closed(factory) -> None:
    with pytest.raises(ValueError):
        factory()


def test_sell_replay_completion_and_noneligible_evidence_are_deterministic() -> None:
    trades = normalize_individual_trades(
        [
            ["1", "99", "1", "99", "1767225600500", "true", "true"],
            ["2", "101", "1", "101", "1767225601000", "false", "true"],
            ["3", "102", "1", "102", "1767225602000", "false", "true"],
            ["4", "103", "1", "103", "1767225602500", "false", "true"],
        ],
        source_sha256="f" * 64,
    )
    order = RestingLimitOrder.create(
        "sell", "SELL", "100", "0.02", acknowledged_at=START + timedelta(seconds=1)
    )
    result = replay_individual_trades(
        (order,),
        trades,
        EventReplayPolicy.create(participation="0.05", queue_ahead="0"),
        closed_at=START + timedelta(seconds=3),
    )

    assert [item.classification for item in result.trade_evidence] == [
        "NOT_ACKNOWLEDGED_RESTING",
        "NOT_ACKNOWLEDGED_RESTING",
        "FILLED",
        "NO_ELIGIBLE_ORDER",
    ]
    assert result.orders["sell"].remaining == Decimal("0")

    with pytest.raises(ValueError, match="unique"):
        replay_individual_trades(
            (order, order),
            trades,
            EventReplayPolicy.create(participation="0.05", queue_ahead="0"),
            closed_at=START + timedelta(seconds=3),
        )


def test_replay_reports_no_trade_through_and_exhausted_participation() -> None:
    trades = normalize_individual_trades(
        [
            ["1", "101", "1", "101", "1767225601000", "true", "true"],
            ["2", "99", "1", "99", "1767225602000", "true", "true"],
        ],
        source_sha256="a" * 64,
    )
    result = replay_individual_trades(
        (
            RestingLimitOrder.create("a", "BUY", "100", "0.05", acknowledged_at=START),
            RestingLimitOrder.create("b", "BUY", "100", "0.05", acknowledged_at=START),
        ),
        trades,
        EventReplayPolicy.create(participation="0.05", queue_ahead="0"),
        closed_at=START + timedelta(seconds=3),
    )

    assert result.trade_evidence[0].classification == "NO_TRADE_THROUGH"
    assert result.trade_evidence[1].classification == "PARTICIPATION_EXHAUSTED"


def test_multiple_ineligible_orders_preserve_the_strongest_trade_evidence() -> None:
    at_price = normalize_individual_trades(
        [["1", "100", "1", "100", "1767225601000", "true", "true"]],
        source_sha256="b" * 64,
    )
    orders = (
        RestingLimitOrder.create("a", "BUY", "100", "1", acknowledged_at=START),
        RestingLimitOrder.create("b", "BUY", "100", "1", acknowledged_at=START),
    )
    touched = replay_individual_trades(
        orders,
        at_price,
        EventReplayPolicy.create(participation="0.05", queue_ahead="0"),
        closed_at=START + timedelta(seconds=2),
    )
    mismatch = replay_individual_trades(
        orders,
        normalize_individual_trades(
            [["2", "99", "1", "99", "1767225601000", "false", "true"]],
            source_sha256="c" * 64,
        ),
        EventReplayPolicy.create(participation="0.05", queue_ahead="0"),
        closed_at=START + timedelta(seconds=2),
    )

    assert touched.trade_evidence[0].classification == "AT_PRICE_NO_QUEUE_PROOF"
    assert mismatch.trade_evidence[0].classification == "MAKER_SIDE_MISMATCH"


def test_fidelity_report_rejects_missing_or_nonfinite_metrics() -> None:
    with pytest.raises(ValueError, match="missing dimensions"):
        compare_development_fidelity(
            minute={},
            event={},
            minute_dataset_id="minute",
            event_dataset_id="event",
        )

    complete = {
        "return": 0,
        "max_drawdown": 0,
        "fills": 0,
        "cycles": 0,
        "ending_inventory": 0,
        "cost": 0,
        "decisions": 0,
    }
    with pytest.raises(ValueError, match="finite"):
        compare_development_fidelity(
            minute=complete,
            event={**complete, "return": "NaN"},
            minute_dataset_id="minute",
            event_dataset_id="event",
        )
    with pytest.raises(ValueError, match="source-exact decimal"):
        compare_development_fidelity(
            minute=complete,
            event={**complete, "return": "not-a-number"},
            minute_dataset_id="minute",
            event_dataset_id="event",
        )
