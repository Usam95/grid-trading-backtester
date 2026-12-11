from __future__ import annotations

import hashlib
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from types import SimpleNamespace

import pytest

from gridlab.canonical.events import DomainTime
from gridlab.canonical.safety import EvidenceCondition, SymbolCondition
from gridlab.canonical.values import ExactDecimal
from gridlab.runtime.binance_safety_source import (
    BINANCE_PUBLIC_SERVER_TIME_ENDPOINT,
    BinanceExchangeInfoEvidenceV1,
    BinanceSafetySourcePolicyV1,
    BinanceServerTimeEvidenceV1,
)
from gridlab.runtime.paper_clock_venue import map_paper_clock_and_venue_evidence


NOW = DomainTime(datetime(2026, 12, 4, 12, 0, tzinfo=timezone.utc))
POLICY = BinanceSafetySourcePolicyV1(1.0, 4096, timedelta(seconds=2), timedelta(seconds=5))


def _epoch(*, symbol: str = "ETHUSDT", base: str = "ETH", quote: str = "USDT") -> SimpleNamespace:
    rules = SimpleNamespace(
        tick_size=ExactDecimal.parse("0.01", kind="price_increment"),
        minimum_price=ExactDecimal.parse("0.01", kind="price"),
        maximum_price=None,
        step_size=ExactDecimal.parse("0.001", kind="quantity_increment"),
        minimum_quantity=ExactDecimal.parse("0.001", kind="base_quantity"),
        maximum_quantity=None,
        minimum_notional=ExactDecimal.parse("5", kind="quote_quantity"),
        maximum_notional=None,
        symbol_status="TRADING",
        spot_trading_allowed=True,
        limit_maker_supported=True,
    )
    return SimpleNamespace(
        epoch_id="sha256:epoch",
        configuration=SimpleNamespace(symbol=symbol, base_asset=base, quote_asset=quote),
        venue_rules=rules,
    )


def _sources(*, received_age: timedelta = timedelta(seconds=1), status: str = "TRADING"):
    received = DomainTime(NOW.value - received_age)
    server_raw = b'{"serverTime":1796385600000}'
    server = BinanceServerTimeEvidenceV1(
        POLICY.identity,
        BINANCE_PUBLIC_SERVER_TIME_ENDPOINT,
        DomainTime(received.value - timedelta(milliseconds=100)),
        received,
        NOW,
        server_raw,
        hashlib.sha256(server_raw).hexdigest(),
    )
    exchange_raw = (
        '{"symbols":[{"symbol":"ETHUSDT","status":"'
        + status
        + '","baseAsset":"ETH","quoteAsset":"USDT","isSpotTradingAllowed":true,'
        + '"orderTypes":["LIMIT","LIMIT_MAKER"],"filters":['
        '{"filterType":"PRICE_FILTER","minPrice":"0.01","maxPrice":"0.00","tickSize":"0.01"},'
        '{"filterType":"LOT_SIZE","minQty":"0.001","maxQty":"0.000","stepSize":"0.001"},'
        '{"filterType":"MIN_NOTIONAL","minNotional":"5"}]}]}'
    ).encode()
    exchange = BinanceExchangeInfoEvidenceV1(
        POLICY.identity,
        "https://data-api.binance.vision/api/v3/exchangeInfo?symbol=ETHUSDT",
        "ETHUSDT",
        received,
        exchange_raw,
        hashlib.sha256(exchange_raw).hexdigest(),
        status,
        "ETH",
        "USDT",
        ("PRICE_FILTER", "LOT_SIZE", "MIN_NOTIONAL"),
    )
    return server, exchange


def test_maps_current_source_bound_server_time_and_exchange_rules() -> None:
    server, exchange = _sources()
    clock, venue = map_paper_clock_and_venue_evidence(
        server_time=server,
        exchange_info=exchange,
        policy=POLICY,
        decision_time=NOW,
        scheduling_delay=ExactDecimal.parse("0.025", kind="duration_seconds"),
        epoch=_epoch(),
    )
    assert clock.condition is EvidenceCondition.HEALTHY
    assert clock.venue_time == NOW
    assert clock.scheduling_delay.decimal == Decimal("0.025")
    assert clock.evidence_id != server.identity
    assert venue.condition is SymbolCondition.TRADING
    assert venue.observed_at == exchange.received_at
    assert exchange.identity in venue.source


@pytest.mark.parametrize("status", ["BREAK", "HALT"])
def test_non_trading_symbol_fails_closed_as_suspended(status: str) -> None:
    server, exchange = _sources(status=status)
    # Status is also part of active epoch venue rules; the adapter accepts a
    # matching non-trading observation but it never yields a trading condition.
    epoch = _epoch()
    epoch.venue_rules.symbol_status = status
    _, venue = map_paper_clock_and_venue_evidence(
        server_time=server,
        exchange_info=exchange,
        policy=POLICY,
        decision_time=NOW,
        scheduling_delay=ExactDecimal.parse("0", kind="duration_seconds"),
        epoch=epoch,
    )
    assert venue.condition is SymbolCondition.SUSPENDED


def test_rejects_stale_policy_identity_assets_and_exact_filter_mismatch() -> None:
    server, exchange = _sources(received_age=timedelta(seconds=6))
    kwargs = dict(
        server_time=server,
        exchange_info=exchange,
        policy=POLICY,
        decision_time=NOW,
        scheduling_delay=ExactDecimal.parse("0", kind="duration_seconds"),
        epoch=_epoch(),
    )
    with pytest.raises(ValueError, match="stale"):
        map_paper_clock_and_venue_evidence(**kwargs)

    server, exchange = _sources()
    kwargs.update(server_time=server, exchange_info=exchange, epoch=_epoch(base="WRONG"))
    with pytest.raises(ValueError, match="assets"):
        map_paper_clock_and_venue_evidence(**kwargs)

    kwargs.update(epoch=_epoch())
    altered_raw = exchange.raw_payload.replace(b'"tickSize":"0.01"', b'"tickSize":"0.02"')
    kwargs["exchange_info"] = BinanceExchangeInfoEvidenceV1(
        exchange.policy_identity,
        exchange.endpoint,
        exchange.symbol,
        exchange.received_at,
        altered_raw,
        hashlib.sha256(altered_raw).hexdigest(),
        exchange.symbol_status,
        exchange.base_asset,
        exchange.quote_asset,
        exchange.filter_types,
    )
    with pytest.raises(ValueError, match="tickSize"):
        map_paper_clock_and_venue_evidence(**kwargs)


def test_rejects_policy_mismatch_and_invalid_scheduler_delay() -> None:
    server, exchange = _sources()
    args = dict(
        server_time=server,
        exchange_info=exchange,
        policy=BinanceSafetySourcePolicyV1(1.0, 4096, timedelta(seconds=1), timedelta(seconds=5)),
        decision_time=NOW,
        scheduling_delay=ExactDecimal.parse("0", kind="duration_seconds"),
        epoch=_epoch(),
    )
    with pytest.raises(ValueError, match="active safety policy"):
        map_paper_clock_and_venue_evidence(**args)
    args["policy"] = POLICY
    args["scheduling_delay"] = ExactDecimal.parse("-1", kind="duration_seconds")
    with pytest.raises(ValueError, match="scheduler delay"):
        map_paper_clock_and_venue_evidence(**args)


@pytest.mark.parametrize("field", ["server_time", "exchange_info"])
def test_rejects_forged_foreign_endpoint(field: str) -> None:
    server, exchange = _sources()
    if field == "server_time":
        server = BinanceServerTimeEvidenceV1(
            server.policy_identity,
            "https://attacker.invalid/api/v3/time",
            server.request_started_at,
            server.received_at,
            server.server_time,
            server.raw_payload,
            server.payload_sha256,
        )
        match = "server-time evidence came from an unexpected endpoint"
    else:
        exchange = BinanceExchangeInfoEvidenceV1(
            exchange.policy_identity,
            "https://attacker.invalid/api/v3/exchangeInfo",
            exchange.symbol,
            exchange.received_at,
            exchange.raw_payload,
            exchange.payload_sha256,
            exchange.symbol_status,
            exchange.base_asset,
            exchange.quote_asset,
            exchange.filter_types,
        )
        match = "exchangeInfo evidence came from an unexpected endpoint"
    with pytest.raises(ValueError, match=match):
        map_paper_clock_and_venue_evidence(
            server_time=server,
            exchange_info=exchange,
            policy=POLICY,
            decision_time=NOW,
            scheduling_delay=ExactDecimal.parse("0", kind="duration_seconds"),
            epoch=_epoch(),
        )
