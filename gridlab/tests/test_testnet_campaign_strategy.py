from __future__ import annotations

from dataclasses import replace
from datetime import datetime, timedelta, timezone

import pytest

from gridlab.accounting.allocation import (
    AllocationProjection,
    allocation_funding_batch,
    apply_posting_batch,
)
from gridlab.canonical.events import DomainTime, EventSource
from gridlab.canonical.values import ExactDecimal
from gridlab.runtime.market_data import BestBidOffer
from gridlab.runtime.testnet_campaign_strategy import (
    CampaignLossBaselines,
    validate_pinned_venue_rules_refresh,
)
from test_ticket167_testnet_symbol_decisions import _rules


NOW = DomainTime(datetime(2026, 12, 12, 12, 0, tzinfo=timezone.utc))


def _allocation(*, assets: dict[str, str] | None = None):
    projection = AllocationProjection.initial("campaign-run", "canonical-allocation")
    funding = allocation_funding_batch(
        run_id=projection.run_id,
        allocation_id=projection.allocation_id,
        grid_plan_epoch_id="sha256:" + "1" * 64,
        source_event_id="campaign-opening-funding",
        event_time=NOW,
        processing_position=1,
        assets={
            asset: ExactDecimal.parse(value, kind="native_asset_quantity")
            for asset, value in (assets or {"USDT": "60"}).items()
        },
    )
    return apply_posting_batch(projection, funding)


def _quote(*, received_at: DomainTime = NOW) -> BestBidOffer:
    return BestBidOffer(
        schema_version="market-bbo/v1",
        source_event_key="eth-bbo-1",
        source_sequence=1,
        symbol="ETHUSDT",
        event_time=received_at,
        received_time=received_at,
        bid_price="1500",
        bid_quantity="1",
        ask_price="1501",
        ask_quantity="1",
    )


def test_campaign_loss_baselines_open_and_advance_utc_day() -> None:
    allocation = _allocation()
    baselines = CampaignLossBaselines.open(allocation, NOW)

    next_day = DomainTime(NOW.value + timedelta(days=1, seconds=2))
    updated, facts = baselines.mark(
        allocation, at=next_day, best_bid_offer=_quote(received_at=next_day),
    )

    assert updated.initial_equity.decimal == 60
    assert updated.risk_day_baseline.decimal == 60
    assert updated.run_high_water_mark.decimal == 60
    assert facts.conservative_liquidation_equity.decimal == 60
    assert updated.risk_day == next_day.value.date().isoformat()


def test_campaign_loss_baselines_reject_existing_inventory_at_open() -> None:
    with pytest.raises(ValueError, match="only its quote asset"):
        CampaignLossBaselines.open(_allocation(assets={"USDT": "60", "ETH": "0.01"}), NOW)


def test_campaign_loss_baselines_reject_stale_quote() -> None:
    baselines = CampaignLossBaselines.open(_allocation(), NOW)
    stale = DomainTime(NOW.value - timedelta(seconds=6))

    with pytest.raises(ValueError, match="fresh BBO"):
        baselines.mark(_allocation(), at=NOW, best_bid_offer=_quote(received_at=stale))


def test_six_hour_pinned_plan_accepts_fresh_unchanged_venue_rules() -> None:
    pinned_at = DomainTime(NOW.value - timedelta(hours=6))
    pinned = _rules("ETHUSDT", pinned_at).evidence
    refreshed = replace(
        pinned,
        observed_at=NOW,
        source=EventSource("binance-testnet", "exchangeInfo:ETHUSDT"),
    )

    assert validate_pinned_venue_rules_refresh(
        pinned, refreshed, symbol="ETHUSDT", at=NOW,
    ) is refreshed


@pytest.mark.parametrize("mutation", ["economics", "stale", "wrong-symbol-provenance"])
def test_venue_rule_refresh_refuses_changed_stale_or_unbound_evidence(mutation: str) -> None:
    pinned_at = DomainTime(NOW.value - timedelta(hours=6))
    pinned = _rules("ETHUSDT", pinned_at).evidence
    refreshed = replace(
        pinned,
        observed_at=NOW,
        source=EventSource("binance-testnet", "exchangeInfo:ETHUSDT"),
    )
    at = NOW
    if mutation == "economics":
        refreshed = replace(refreshed, tick_size=ExactDecimal.parse("0.02", kind="price_increment"))
    elif mutation == "stale":
        refreshed = replace(refreshed, observed_at=DomainTime(NOW.value - timedelta(minutes=15, seconds=1)))
    else:
        refreshed = replace(
            refreshed, source=EventSource("binance-testnet", "exchangeInfo:BTCUSDT"),
        )

    with pytest.raises(ValueError):
        validate_pinned_venue_rules_refresh(pinned, refreshed, symbol="ETHUSDT", at=at)
