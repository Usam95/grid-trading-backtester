"""Map admitted Binance safety-source evidence to canonical Paper safety facts.

This pure adapter performs no I/O. It requires the caller to supply the active
policy, decision time, scheduler-delay measurement, and exact canonical epoch.
"""

from __future__ import annotations

import hashlib
import json
from datetime import datetime, timedelta, timezone
from dataclasses import replace
from decimal import Decimal, InvalidOperation

from gridlab.canonical._identity import content_identity
from gridlab.canonical.events import DomainTime, EventSource
from gridlab.canonical.plan import GridPlanEpoch, VenueRuleEvidence
from gridlab.canonical.safety import (
    ClockEvidence,
    EvidenceCondition,
    SymbolCondition,
    VenueConditionEvidence,
)
from gridlab.canonical.values import ExactDecimal
from gridlab.runtime.binance_safety_source import (
    BINANCE_PUBLIC_SERVER_TIME_ENDPOINT,
    BINANCE_PUBLIC_REST_ENDPOINT,
    BinanceExchangeInfoEvidenceV1,
    BinanceSafetySourcePolicyV1,
    BinanceServerTimeEvidenceV1,
    _decode_object,
)
from gridlab.runtime.testnet_rules import venue_rules_from_exchange_info

_EPOCH = datetime(1970, 1, 1, tzinfo=timezone.utc)


def production_venue_rules_from_exchange_info(
    evidence: BinanceExchangeInfoEvidenceV1,
) -> VenueRuleEvidence:
    """Build initial exact Spot rules from one checksum-bound public response.

    This is the only production filter source for an Engineering Paper seed.
    It parses the retained exchangeInfo payload rather than deriving filters
    from a symbol name, test fixture, or previously configured venue.
    """
    if not isinstance(evidence, BinanceExchangeInfoEvidenceV1):
        raise TypeError(
            "initial production venue rules require typed Binance exchangeInfo evidence"
        )
    if (
        evidence.endpoint
        != BINANCE_PUBLIC_REST_ENDPOINT + f"/api/v3/exchangeInfo?symbol={evidence.symbol}"
    ):
        raise ValueError(
            "initial production venue rules require the fixed public exchangeInfo endpoint"
        )
    if hashlib.sha256(evidence.raw_payload).hexdigest() != evidence.payload_sha256:
        raise ValueError("exchangeInfo payload checksum does not match its evidence")
    payload = _decode_object(evidence.raw_payload)
    symbols = payload.get("symbols")
    if not isinstance(symbols, list):
        raise ValueError("exchangeInfo raw symbol list is absent")
    matches = [
        item for item in symbols if isinstance(item, dict) and item.get("symbol") == evidence.symbol
    ]
    if len(matches) != 1:
        raise ValueError("exchangeInfo raw payload does not uniquely bind the symbol")
    symbol = matches[0]
    if any(
        symbol.get(key) != expected
        for key, expected in (
            ("status", evidence.symbol_status),
            ("baseAsset", evidence.base_asset),
            ("quoteAsset", evidence.quote_asset),
        )
    ):
        raise ValueError("exchangeInfo typed summary differs from its raw payload")
    if evidence.symbol_status != "TRADING":
        raise ValueError("Engineering Paper requires a TRADING Spot symbol")
    if symbol.get("isSpotTradingAllowed") is not True:
        raise ValueError("exchangeInfo does not confirm Spot trading is allowed")
    order_types = symbol.get("orderTypes")
    if (
        not isinstance(order_types, list)
        or any(not isinstance(value, str) or not value for value in order_types)
        or len(order_types) != len(set(order_types))
        or "LIMIT" not in order_types
        or "LIMIT_MAKER" not in order_types
    ):
        raise ValueError("exchangeInfo does not confirm LIMIT and LIMIT_MAKER support")
    filters = symbol.get("filters")
    if not isinstance(filters, list) or not all(isinstance(item, dict) for item in filters):
        raise ValueError("exchangeInfo exact filters are missing or malformed")
    filter_types = tuple(item.get("filterType") for item in filters)
    if (
        any(not isinstance(value, str) or not value for value in filter_types)
        or len(filter_types) != len(set(filter_types))
        or filter_types != evidence.filter_types
    ):
        raise ValueError("exchangeInfo filter summary differs from its raw payload")
    return venue_rules_from_exchange_info(
        payload,
        symbol=evidence.symbol,
        source=EventSource(
            system="binance-public",
            stream=f"exchangeInfo:{evidence.identity}",
        ),
        observed_at=evidence.received_at,
        environment="production",
    )


def map_paper_clock_and_venue_evidence(
    *,
    server_time: BinanceServerTimeEvidenceV1,
    exchange_info: BinanceExchangeInfoEvidenceV1,
    policy: BinanceSafetySourcePolicyV1,
    decision_time: DomainTime,
    scheduling_delay: ExactDecimal,
    epoch: GridPlanEpoch,
) -> tuple[ClockEvidence, VenueConditionEvidence]:
    """Produce source-bound facts, refusing stale or epoch-incompatible inputs."""
    if scheduling_delay.kind != "duration_seconds" or scheduling_delay.decimal < 0:
        raise ValueError("an explicit non-negative scheduler delay is required")
    if (
        server_time.policy_identity != policy.identity
        or exchange_info.policy_identity != policy.identity
    ):
        raise ValueError("clock and exchangeInfo must use the active safety policy")
    if not server_time.is_fresh_at(decision_time, policy=policy):
        raise ValueError("Binance server-time evidence is stale at the decision boundary")
    if not exchange_info.is_fresh_at(decision_time, policy=policy):
        raise ValueError("Binance exchangeInfo evidence is stale at the decision boundary")

    configuration = epoch.configuration
    if (
        exchange_info.symbol != configuration.symbol
        or exchange_info.base_asset != configuration.base_asset
        or exchange_info.quote_asset != configuration.quote_asset
    ):
        raise ValueError("exchangeInfo symbol and assets do not match the canonical epoch")
    if (
        exchange_info.endpoint
        != BINANCE_PUBLIC_REST_ENDPOINT + f"/api/v3/exchangeInfo?symbol={exchange_info.symbol}"
    ):
        raise ValueError("exchangeInfo evidence came from an unexpected endpoint")
    if server_time.endpoint != BINANCE_PUBLIC_SERVER_TIME_ENDPOINT:
        raise ValueError("server-time evidence came from an unexpected endpoint")
    if server_time.received_at.value < server_time.request_started_at.value:
        raise ValueError("server-time response cannot precede its request")
    if hashlib.sha256(server_time.raw_payload).hexdigest() != server_time.payload_sha256:
        raise ValueError("server-time payload checksum does not match its evidence")
    if hashlib.sha256(exchange_info.raw_payload).hexdigest() != exchange_info.payload_sha256:
        raise ValueError("exchangeInfo payload checksum does not match its evidence")
    clock_payload = _decode_object(server_time.raw_payload)
    raw_server_time = clock_payload.get("serverTime")
    if type(raw_server_time) is not int or raw_server_time <= 0:
        raise ValueError("raw server-time payload lacks a positive integer serverTime")
    try:
        parsed_server_time = DomainTime(_EPOCH + timedelta(milliseconds=raw_server_time))
    except (OverflowError, OSError, ValueError) as exc:
        raise ValueError("raw serverTime is outside the supported range") from exc
    if parsed_server_time != server_time.server_time:
        raise ValueError("typed server time differs from the observed raw serverTime")
    if server_time.measured_clock_skew > policy.max_clock_skew:
        raise ValueError("observed server time exceeds the active clock-skew policy")

    _validate_exact_epoch_filters(exchange_info, epoch)
    rules = epoch.venue_rules
    if rules.symbol_status != exchange_info.symbol_status:
        raise ValueError("epoch symbol status differs from current exchangeInfo")
    if exchange_info.symbol_status == "TRADING":
        condition = SymbolCondition.TRADING
    else:
        # A non-TRADING venue state can only reduce authority. Unknown or
        # venue-specific values are preserved in evidence identity below.
        condition = SymbolCondition.SUSPENDED

    clock_id = content_identity(
        "engineering-paper-clock-evidence/v1",
        {
            "source_evidence_id": server_time.identity,
            "policy_identity": policy.identity,
            "decision_time": decision_time,
            "scheduling_delay": scheduling_delay,
            "epoch_id": epoch.epoch_id,
        },
    )
    clock = ClockEvidence(
        schema_version="clock-evidence/v1",
        condition=EvidenceCondition.HEALTHY,
        request_sent_at=server_time.request_started_at,
        response_received_at=server_time.received_at,
        venue_time=server_time.server_time,
        scheduling_delay=scheduling_delay,
        authenticated_timestamp_rejected=False,
        evidence_id=clock_id,
    )
    venue_id = content_identity(
        "engineering-paper-venue-condition-evidence/v1",
        {
            "source_evidence_id": exchange_info.identity,
            "policy_identity": policy.identity,
            "decision_time": decision_time,
            "epoch_id": epoch.epoch_id,
            "symbol": exchange_info.symbol,
            "base_asset": exchange_info.base_asset,
            "quote_asset": exchange_info.quote_asset,
            "symbol_status": exchange_info.symbol_status,
            "condition": condition,
        },
    )
    venue = VenueConditionEvidence(
        schema_version="venue-condition-evidence/v1",
        condition=condition,
        observed_at=exchange_info.received_at,
        evidence_id=venue_id,
        source=f"binance-public-exchangeInfo:{exchange_info.identity}",
        wind_down_deadline=None,
    )
    return clock, venue


def current_venue_rule_evidence_from_exchange_info(
    *,
    exchange_info: BinanceExchangeInfoEvidenceV1,
    policy: BinanceSafetySourcePolicyV1,
    decision_time: DomainTime,
    epoch: GridPlanEpoch,
) -> VenueRuleEvidence:
    """Refresh only the timestamp and source identity after exact rule equality.

    This does not update venue filters from a changed response. The response
    must match the epoch's immutable exact rule values and capabilities.
    """
    if exchange_info.policy_identity != policy.identity:
        raise ValueError("exchangeInfo must use the active safety policy")
    if not exchange_info.is_fresh_at(decision_time, policy=policy):
        raise ValueError("Binance exchangeInfo evidence is stale at the decision boundary")
    if (
        exchange_info.endpoint
        != BINANCE_PUBLIC_REST_ENDPOINT + f"/api/v3/exchangeInfo?symbol={exchange_info.symbol}"
    ):
        raise ValueError("exchangeInfo evidence came from an unexpected endpoint")
    if hashlib.sha256(exchange_info.raw_payload).hexdigest() != exchange_info.payload_sha256:
        raise ValueError("exchangeInfo payload checksum does not match its evidence")
    if (
        exchange_info.symbol != epoch.configuration.symbol
        or exchange_info.base_asset != epoch.configuration.base_asset
        or exchange_info.quote_asset != epoch.configuration.quote_asset
    ):
        raise ValueError("exchangeInfo symbol and assets do not match the canonical epoch")
    if epoch.venue_rules.symbol_status != exchange_info.symbol_status:
        raise ValueError("epoch symbol status differs from current exchangeInfo")
    _validate_exact_epoch_filters(exchange_info, epoch)
    return _current_venue_rules_from_validated_exchange_info(exchange_info, epoch)


def _current_venue_rules_from_validated_exchange_info(
    exchange_info: BinanceExchangeInfoEvidenceV1, epoch: GridPlanEpoch
) -> VenueRuleEvidence:
    return replace(
        epoch.venue_rules,
        source=EventSource(
            system="binance-public",
            stream=f"exchange-info:{exchange_info.identity}",
        ),
        observed_at=exchange_info.received_at,
    )


def _validate_exact_epoch_filters(
    evidence: BinanceExchangeInfoEvidenceV1, epoch: GridPlanEpoch
) -> None:
    """Compare exchangeInfo's exact raw filter values to the active epoch."""
    try:
        payload = _decode_object(evidence.raw_payload)
        symbols = payload.get("symbols")
        if not isinstance(symbols, list):
            raise ValueError("exchangeInfo symbol list is absent")
        matches = [
            item
            for item in symbols
            if isinstance(item, dict) and item.get("symbol") == evidence.symbol
        ]
        if len(matches) != 1:
            raise ValueError("exchangeInfo raw payload does not uniquely bind the symbol")
        symbol = matches[0]
        if any(
            symbol.get(key) != expected
            for key, expected in (
                ("status", evidence.symbol_status),
                ("baseAsset", evidence.base_asset),
                ("quoteAsset", evidence.quote_asset),
            )
        ):
            raise ValueError("exchangeInfo summary differs from its raw payload")
        if type(symbol.get("isSpotTradingAllowed")) is not bool:
            raise ValueError("exchangeInfo Spot trading capability is missing or malformed")
        if symbol["isSpotTradingAllowed"] != epoch.venue_rules.spot_trading_allowed:
            raise ValueError("exchangeInfo Spot trading capability differs from epoch rules")
        order_types = symbol.get("orderTypes")
        if (
            not isinstance(order_types, list)
            or any(not isinstance(value, str) or not value for value in order_types)
            or len(order_types) != len(set(order_types))
        ):
            raise ValueError("exchangeInfo order types are missing or malformed")
        if "LIMIT" not in order_types:
            raise ValueError("exchangeInfo does not permit the Paper LIMIT order style")
        if ("LIMIT_MAKER" in order_types) != epoch.venue_rules.limit_maker_supported:
            raise ValueError("exchangeInfo maker-order capability differs from epoch rules")
        filters = symbol.get("filters")
        if not isinstance(filters, list) or not all(isinstance(item, dict) for item in filters):
            raise ValueError("exchangeInfo raw filters are malformed")
        by_type = {item.get("filterType"): item for item in filters}
        if len(by_type) != len(filters) or tuple(by_type) != evidence.filter_types:
            raise ValueError("exchangeInfo filter summary differs from its raw payload")
        price = by_type["PRICE_FILTER"]
        lot = by_type["LOT_SIZE"]
        notional = by_type.get("NOTIONAL") or by_type.get("MIN_NOTIONAL")
        if not isinstance(notional, dict):
            raise ValueError("exchangeInfo lacks a supported exact notional filter")
        rules = epoch.venue_rules
        checks = (
            (price, "tickSize", rules.tick_size),
            (price, "minPrice", rules.minimum_price),
            (lot, "stepSize", rules.step_size),
            (lot, "minQty", rules.minimum_quantity),
            (notional, "minNotional", rules.minimum_notional),
        )
        for filter_row, field, expected in checks:
            if _exact_filter_value(filter_row, field) != expected.decimal:
                raise ValueError(f"exchangeInfo {field} differs from the active epoch venue rules")
        _check_optional_filter(price, "maxPrice", rules.maximum_price)
        _check_optional_filter(lot, "maxQty", rules.maximum_quantity)
        _check_optional_filter(notional, "maxNotional", rules.maximum_notional)
    except (KeyError, TypeError, InvalidOperation, json.JSONDecodeError) as exc:
        raise ValueError("exchangeInfo raw exact filters are incomplete or invalid") from exc


def _exact_filter_value(row: dict[str, object], field: str) -> Decimal:
    value = row.get(field)
    if not isinstance(value, str) or not value:
        raise ValueError(f"exchangeInfo filter field {field} is missing")
    parsed = Decimal(value)
    if not parsed.is_finite():
        raise ValueError(f"exchangeInfo filter field {field} is non-finite")
    return parsed


def _check_optional_filter(
    row: dict[str, object], field: str, expected: ExactDecimal | None
) -> None:
    raw = row.get(field)
    if expected is None:
        if raw is not None and _exact_filter_value(row, field) != Decimal(0):
            raise ValueError(f"unexpected active exchangeInfo limit {field}")
        return
    if _exact_filter_value(row, field) != expected.decimal:
        raise ValueError(f"exchangeInfo {field} differs from the active epoch venue rules")
