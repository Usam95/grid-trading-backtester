"""Offline opening evidence uses real canonical previews and public Kline codecs."""

import json
from dataclasses import replace
from datetime import timedelta
from decimal import Decimal
from types import SimpleNamespace

import pytest

from gridlab.canonical.adaptation import AdaptationState
from gridlab.canonical.events import DomainTime
from gridlab.canonical.initial_epoch import BootstrapEvidence
from gridlab.runtime.binance_public import (
    BinanceHttpResponse,
    BinancePublicMarketDataConfig,
    BinancePublicMarketDataEnvironment,
    parse_binance_public_klines_rest_page,
)
from gridlab.runtime.market_data import BestBidOffer
from gridlab.runtime.testnet_account_store import SQLiteTestnetAccountStore
from gridlab.runtime.testnet_application import _observed_testnet_clock_evidence
from gridlab.runtime.testnet_bootstrap_policy import default_testnet_bootstrap_policy
from gridlab.runtime.testnet_campaign_runner import TestnetCampaignRunner as CampaignRunner
from gridlab.runtime.testnet_campaign_settlement import TestnetCampaignCheckpoint as CampaignCheckpoint
from gridlab.runtime.testnet_campaign_venue import TestnetCampaignProposalInputs as ProposalInputs
from gridlab.runtime.testnet_opening_capture import (
    verify_testnet_opening_capture,
    write_testnet_opening_capture,
)
from gridlab.runtime.testnet_private_api import TestnetRestEvidence as RestEvidence
from gridlab.runtime.testnet_rules import testnet_exchange_info_source as exchange_source, venue_rules_from_exchange_info
from gridlab.runtime.testnet_shared_admission import SQLiteTestnetAdmissionStore
from gridlab.runtime.testnet_symbol_decisions import (
    TestnetClosedCandleWindow,
    TestnetSymbolVenueRules,
    build_testnet_grid_proposal,
)
from test_ticket167_testnet_symbol_decisions import _policy, _safety
from test_ticket168_testnet_shared_admission import NOW, _manifest, _quote
from test_ticket164_testnet_transport import exact


def _receipt(path, body):
    return RestEvidence("GET", path, body, json.dumps(body, separators=(",", ":")), NOW, 200)


def _inputs(tmp_path):
    template = _manifest(shared_cap="40.00")
    manifest = replace(template, unallocated_quote=_quote("30"), grids=tuple(
        replace(profile, allocated_quote=_quote("60"), principal_quote=_quote("15"),
                level_count_including_bounds=2) for profile in template.grids))
    generation = "sha256:" + "a" * 64
    path = tmp_path / "campaign.sqlite3"
    account = SQLiteTestnetAccountStore(path)
    account.pin_campaign("opening-fixture", generation, manifest)
    store = SQLiteTestnetAdmissionStore(path)
    store.initialize_campaign("opening-fixture", generation, initialized_at=NOW)
    runner = CampaignRunner(path, campaign_id="opening-fixture", generation_id=generation,
                                 clock=lambda: NOW)
    markets, allocations, sources, bars, proposals = {}, {}, {}, {}, []
    stamp = int(NOW.value.timestamp() * 1000)
    for profile in manifest.grids:
        symbol = profile.symbol
        btc = symbol == "BTCUSDT"
        price = Decimal("51282.0512821" if btc else "1550")
        body = {"symbols": [{"symbol": symbol, "status": "TRADING", "isSpotTradingAllowed": True,
            "permissions": ["SPOT"], "orderTypes": ["LIMIT", "LIMIT_MAKER"], "filters": [
                {"filterType": "PRICE_FILTER", "minPrice": "0.10" if btc else "0.01",
                 "maxPrice": "0", "tickSize": "0.10" if btc else "0.01"},
                {"filterType": "LOT_SIZE", "minQty": "0.000001" if btc else "0.00001",
                 "maxQty": "0", "stepSize": "0.000001" if btc else "0.00001"},
                {"filterType": "MIN_NOTIONAL", "minNotional": "5"}]}]}
        sources[symbol] = _receipt("/api/v3/exchangeInfo", body)
        rules = venue_rules_from_exchange_info(body, symbol=symbol,
            source=exchange_source(symbol), observed_at=NOW)
        rows = []
        for i in range(6):
            start = stamp - (6 - i) * 60000
            rows.append([start, str(price), str(price * Decimal("1.001")),
                         str(price * Decimal("0.999")), str(price), "10", start + 59999,
                         "0", 1, "0", "0", "0"])
        config = BinancePublicMarketDataConfig(symbol=symbol, kline_1m_enabled=True,
            market_data_environment=BinancePublicMarketDataEnvironment.TESTNET)
        bars[symbol] = parse_binance_public_klines_rest_page(
            BinanceHttpResponse(200, {}, json.dumps(rows).encode()), config=config,
            received_time=NOW, venue_server_time_ms=stamp, generation_identity="stream-" + symbol)
        window = TestnetClosedCandleWindow(symbol, "stream-" + symbol, "1m",
            tuple(bar.closed_kline.candle_bar for bar in bars[symbol]), NOW)
        quote = BestBidOffer("market-bbo/v1", "fixture-quote", 1, symbol, NOW, NOW,
                             str(price), "1", str(price * Decimal("1.001")), "1")
        markets[profile.grid_id] = ProposalInputs(window, TestnetSymbolVenueRules(symbol, rules), quote)
        allocation = store.allocation_projection("opening-fixture", generation, profile.grid_id)
        allocations[profile.grid_id] = allocation
        binding = account.load_grid_run("opening-fixture", generation, profile.grid_id)
        proposals.append(build_testnet_grid_proposal(profile=profile,
            policy=_policy() if btc else default_testnet_bootstrap_policy(("0.0322580645", "0.035", "0.04", "0.01")),
            candles=window, venue_rules=markets[profile.grid_id].rules,
            bootstrap_evidence=BootstrapEvidence("bootstrap-evidence/v1", True,
                exact("0", "base_quantity"), "bootstrap-" + profile.grid_id),
            allocation=allocation, safety=_safety(AdaptationState.RANGE_NORMAL, NOW),
            run_id=binding.run_id, allocation_id=binding.canonical_allocation_id, decision_time=NOW))
    plan = runner.preview_initial_orders(proposals, at=NOW, expires_at=DomainTime(NOW.value + timedelta(minutes=1)))
    checkpoint = CampaignCheckpoint("testnet-campaign-checkpoint/v1", runner.account_scope_id,
        generation, NOW, "fixture-account-state", True,
        tuple((key, value.fingerprint) for key, value in sorted(allocations.items())), (), (), (), (), (), (), (), (), (), ())
    clock = _receipt("/api/v3/time", {"serverTime": stamp})
    evidence = _observed_testnet_clock_evidence(discovery=SimpleNamespace(server_time_response=clock),
                                               request_started_at=NOW)
    return dict(plan=plan, manifest=manifest, markets=markets, allocations=allocations, checkpoint=checkpoint,
                clock_evidence=evidence, rule_sources=sources, public_bars=bars, clock_samples=((NOW, clock),))


def test_opening_capture_roundtrip_and_rejects_substitution(tmp_path):
    inputs = _inputs(tmp_path)
    path = tmp_path / "opening"
    report = write_testnet_opening_capture(path, **inputs)
    assert report == verify_testnet_opening_capture(path, **inputs)
    assert report["preview_set_digest"] == inputs["plan"].preview_set.preview_set_digest
    assert report["records"] == 15
    with pytest.raises(FileExistsError):
        write_testnet_opening_capture(path, **inputs)
    wrong = dict(inputs, checkpoint=replace(inputs["checkpoint"], generation_id="other"))
    with pytest.raises(ValueError, match="checkpoint"):
        verify_testnet_opening_capture(path, **wrong)
    altered = dict(inputs, public_bars=dict(inputs["public_bars"]))
    altered["public_bars"]["BTCUSDT"] = tuple(reversed(altered["public_bars"]["BTCUSDT"]))
    with pytest.raises(ValueError, match="candle"):
        verify_testnet_opening_capture(path, **altered)


def test_opening_rejects_private_or_inconsistent_public_evidence_before_writing(tmp_path):
    inputs = _inputs(tmp_path)
    inputs["clock_samples"] = ((NOW, _receipt("/api/v3/account", {"serverTime": 1})),)
    with pytest.raises(ValueError, match="public"):
        write_testnet_opening_capture(tmp_path / "private", **inputs)
    assert not (tmp_path / "private").exists()
