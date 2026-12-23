"""Bounded production-public preflight for Engineering Paper campaigns.

No credentials, streams or execution adapters are used here. Injected transports
are trusted test seams. All decisions use the existing Ticket 108 parsers and
the canonical campaign preview builder.
"""

from __future__ import annotations

import time
from dataclasses import dataclass
from decimal import Decimal
from typing import Callable, Mapping

from gridlab.canonical._identity import content_identity
from gridlab.canonical.events import DomainTime
from gridlab.runtime.binance_public import (
    BinancePublicMarketDataEnvironment,
    BinancePublicKlineRestTransport,
    UrllibBinancePublicKlineRestTransport,
)
from gridlab.runtime.binance_safety_source import (
    BinanceServerTimeEvidenceV1,
    BinanceSafetyRestTransport,
    BinanceSafetySourceCollector,
    UrllibBinanceSafetyRestTransport,
)
from gridlab.runtime.paper_campaign import CampaignPreview, preview_campaign
from gridlab.runtime.paper_campaign_plan import PaperGridWarmup
from gridlab.runtime.paper_campaign_preflight import (
    SUPPORTED_SYMBOLS,
    PaperCampaignBudgets,
    PaperGridPreflight,
    required_launch_budgets,
    validate_paper_campaign_budgets,
)
from gridlab.runtime.paper_clock import PaperClock, calibrate_paper_clock
from gridlab.runtime.paper_launch import (
    ADAPTATION_CANDLE_COUNT,
    MAX_INITIAL_KLINE_RESPONSE_BYTES,
    _InitialKlineHistory,
    _market_policy,
    _parse_initial_kline_history,
    _safety_source_policy,
    _utc_now,
    engineering_paper_shakedown_adaptation_policy,
)


@dataclass(frozen=True, slots=True)
class PreparedPaperCampaign:
    preview: CampaignPreview
    clock: PaperClock
    histories: tuple[_InitialKlineHistory, ...]
    clock_samples: tuple[BinanceServerTimeEvidenceV1, ...] = ()


def prepare_paper_campaign(
    campaign: str,
    allocations: Mapping[str, Decimal],
    *,
    budgets: PaperCampaignBudgets,
    duration_ms: int,
    safety_transport: BinanceSafetyRestTransport | None = None,
    kline_transport: BinancePublicKlineRestTransport | None = None,
    wall_clock: Callable[[], DomainTime] = _utc_now,
    monotonic: Callable[[], float] = time.monotonic,
) -> PreparedPaperCampaign:
    """Collect at most five production rule/history sets and build the real preview.

    Clock calibration uses three public time requests. Each symbol uses one
    rule request, one time sample and one six-row candle request, sequentially.
    """
    symbols = tuple(allocations)
    if not isinstance(campaign, str) or not campaign.strip():
        raise ValueError("Paper campaign identity required")
    if len(symbols) not in (1, 2, 5) or any(s not in SUPPORTED_SYMBOLS for s in symbols):
        raise ValueError("Paper requires one, two or five supported production symbols")
    if any(not isinstance(v, Decimal) or not v.is_finite() or v <= 0 for v in allocations.values()):
        raise ValueError("Paper allocations must be positive finite decimals")
    # Validate combined resources and duration before public requests.
    from gridlab.runtime.paper_campaign_control import MAX_DURATION_MS
    from gridlab.runtime.paper_launch import (
        SHAKEDOWN_CAPITAL,
        SHAKEDOWN_FEE_RESERVE,
        SHAKEDOWN_PRINCIPAL,
    )

    if (
        type(duration_ms) is not int
        or not 1 <= duration_ms <= MAX_DURATION_MS
        or sum(allocations.values()) + len(symbols) * SHAKEDOWN_FEE_RESERVE.decimal > SHAKEDOWN_CAPITAL.decimal
        or any(
            v < 2 * SHAKEDOWN_PRINCIPAL.decimal + SHAKEDOWN_FEE_RESERVE.decimal
            for v in allocations.values()
        )
    ):
        raise ValueError("infeasible Paper duration or allocation")
    required = required_launch_budgets(len(symbols))
    validate_paper_campaign_budgets(budgets, required)
    if safety_transport is None:
        safety_transport = UrllibBinanceSafetyRestTransport()
    if kline_transport is None:
        kline_transport = UrllibBinancePublicKlineRestTransport(
            market_data_environment=BinancePublicMarketDataEnvironment.PRODUCTION_PUBLIC
        )
    if (
        isinstance(kline_transport, UrllibBinancePublicKlineRestTransport)
        and kline_transport.market_data_environment
        is not BinancePublicMarketDataEnvironment.PRODUCTION_PUBLIC
    ):
        raise ValueError("Paper history requires production public transport")
    policy = _safety_source_policy()
    raw_collector = BinanceSafetySourceCollector(
        transport=safety_transport, policy=policy, clock=wall_clock
    )
    clock_samples = []

    def sample_clock():
        evidence = raw_collector.sample_server_time()
        clock_samples.append(evidence)
        return evidence

    clock = calibrate_paper_clock(sample_clock, monotonic=monotonic)
    collector = BinanceSafetySourceCollector(
        transport=safety_transport,
        policy=policy,
        clock=clock.now,
        clock_uncertainty=clock.uncertainty,
    )
    histories = []
    rules = []
    for symbol in symbols:
        rules.append(collector.collect_exchange_info(symbol=symbol))
        histories.append(
            fetch_campaign_history(symbol, collector, clock, kline_transport, monotonic)
        )
    grids = tuple(
        PaperGridPreflight(
            f"grid-{symbol}", symbol, symbol.removesuffix("USDT"), "USDT", allocations[symbol], rule
        )
        for symbol, rule in zip(symbols, rules, strict=True)
    )
    warmups = tuple(
        PaperGridWarmup(
            h.symbol,
            content_identity(
                "engineering-paper-campaign-generation/v1",
                {
                    "campaign": campaign,
                    "symbol": h.symbol,
                    "history": h.source_identity,
                },
            ),
            h.candles,
        )
        for h in histories
    )
    preview = preview_campaign(campaign, grids, warmups, budgets, clock.now(), duration_ms)
    return PreparedPaperCampaign(preview, clock, tuple(histories), tuple(clock_samples))


def fetch_campaign_history(
    symbol, collector, clock, kline_transport=None, monotonic=time.monotonic
):
    if symbol not in SUPPORTED_SYMBOLS:
        raise ValueError("unsupported campaign symbol")
    if kline_transport is None:
        kline_transport = UrllibBinancePublicKlineRestTransport(
            market_data_environment=BinancePublicMarketDataEnvironment.PRODUCTION_PUBLIC
        )
    policy = _safety_source_policy()
    market = _market_policy()
    adaptation = engineering_paper_shakedown_adaptation_policy()
    server_time = collector.collect_server_time()
    started = clock.now()
    tick = monotonic()
    response = kline_transport.get_klines(
        symbol=symbol,
        interval="1m",
        limit=ADAPTATION_CANDLE_COUNT + 1,
        timeout_seconds=market.max_rest_response_duration_seconds,
        max_response_bytes=MAX_INITIAL_KLINE_RESPONSE_BYTES,
    )
    elapsed = monotonic() - tick
    received = clock.now()
    return _parse_initial_kline_history(
        response=response,
        symbol=symbol,
        request_started_at=started,
        response_received_at=received,
        request_duration_seconds=elapsed,
        server_time_evidence=server_time,
        adaptation_policy=adaptation,
        safety_policy=policy,
        maximum_response_seconds=market.max_rest_response_duration_seconds,
    )


def build_paper_campaign_preview(
    campaign: str, allocations: Mapping[str, Decimal], **kwargs
) -> CampaignPreview:
    return prepare_paper_campaign(campaign, allocations, **kwargs).preview
