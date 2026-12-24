"""File-backed Ticket 180 to local replay export."""
import json
from dataclasses import replace
from decimal import Decimal

import pytest

from gridlab.runtime import binance_public as public
from gridlab.runtime.paired_capture import capture_writer
from gridlab.runtime.paper_campaign_session import PaperRuntimeSession
from gridlab.runtime.paper_campaign_workers import _seal_terminal
from gridlab.runtime.paper_opening_capture import write_opening_capture
from gridlab.runtime.replay_bundle import build_bundle, inspect_bundle
from test_ticket180_paired_capture import _records
from test_ticket181_history import PublicFixture, SYMBOLS, options, prepare_paper_campaign


def campaign(root, *, wrong=False):
    root.mkdir()
    prepared = prepare_paper_campaign(
        "campaign", {s: Decimal(75) for s in SYMBOLS[:2]}, **options(PublicFixture())
    )
    session = PaperRuntimeSession.create(
        root / "runtime", prepared.preview, confirmation=prepared.preview.digest,
        source_identity="sha256:" + "1" * 64, build_identity="sha256:" + "2" * 64,
        now=prepared.preview.decision_time,
    )
    write_opening_capture(session.directory / "opening", prepared)
    for plan in prepared.preview.plans:
        symbol = plan.symbol
        config = public.BinancePublicMarketDataConfig(symbol=symbol)
        opening, trade = _records(symbol)
        gen = replace(opening.generation, source_name=config.generation_source_name,
                      endpoint=config.websocket_endpoint,
                      source_identity="wrong" if wrong else plan.generation_identity)
        with capture_writer(root / symbol, "production_public", symbol, hourly=True) as write:
            write(public.BinanceGenerationStarted(gen))
            write(public.normalize_binance_public_message(
                trade.source_payload, config=config, received_time=trade.received_time,
                generation_identity=gen.source_identity,
            ))
    session.stop(reason="test")
    _seal_terminal(session, prepared)


def test_two_grid_restart_and_corruption(tmp_path):
    root, bundle = tmp_path / "source", tmp_path / "bundle"
    campaign(root)
    (root / "unrelated.env").write_text("API_KEY=never-export")
    report = build_bundle(root, bundle)
    assert report == inspect_bundle(bundle, expected=report["identity"])
    assert report["holdings"] == {"USDT": "500"}
    assert not report["complete"]
    assert set(report["symbols"]) == set(SYMBOLS[:2])
    for result in report["symbols"].values():
        assert result["counts"]["market:TRADE"] == 1
        assert result["issues"] and not result["usable_intervals"]
    assert not list(bundle.rglob("*.sqlite3"))
    assert not list(bundle.rglob("*.env"))
    from gridlab.runtime.replay_storage import publish, download
    store = tmp_path / "store"
    options = dict(budget_bytes=16 * 1024**2, validate=inspect_bundle)
    identity = publish(bundle, store, **options)
    downloaded = download(store, identity, tmp_path / "downloaded", **options)
    assert inspect_bundle(downloaded, expected=report["identity"]) == report
    manifest = bundle / "bundle.json"
    original = manifest.read_bytes()
    altered = json.loads(original)
    altered["origin"] = "testnet"
    manifest.write_text(json.dumps(altered))
    with pytest.raises(ValueError):
        inspect_bundle(bundle)
    manifest.write_bytes(original)
    part = next((bundle / "BTCUSDT").glob("*.gz"))
    content = part.read_bytes()
    part.write_bytes(content[:-4])
    with pytest.raises(ValueError):
        inspect_bundle(bundle)
    part.unlink()
    with pytest.raises(ValueError):
        inspect_bundle(bundle)


def test_wrong_grid_generation_cannot_publish(tmp_path):
    campaign(tmp_path / "source", wrong=True)
    with pytest.raises(ValueError, match="generation"):
        build_bundle(tmp_path / "source", tmp_path / "bundle")
    assert not (tmp_path / "bundle/bundle.json").exists()


def test_recorded_testnet_pair_is_distinct_from_public_recorder(tmp_path):
    from gridlab.runtime.campaign_capture import CampaignCapture, seal_testnet_journal
    from gridlab.runtime.testnet_opening_capture import write_testnet_opening_capture
    from gridlab.runtime.testnet_shared_admission import SQLiteTestnetAdmissionStore
    from test_ticket180_testnet_opening import _inputs, NOW

    inputs = _inputs(tmp_path)
    database = tmp_path / "campaign.sqlite3"
    root = tmp_path / "capture"
    symbols = tuple(inputs["public_bars"])

    class Observed(CampaignCapture):
        def _capture(self, symbol):
            with capture_writer(root / symbol, "testnet", symbol, hourly=True) as write:
                for event in _records(symbol):
                    write(event)
            self.stop.wait(10)
            return {"public_coverage_complete": False}

    with Observed(root, public.BinancePublicMarketDataEnvironment.TESTNET,
                  symbols, clock=lambda: NOW) as recorder:
        write_testnet_opening_capture(root / "opening", **inputs)
        for symbol in symbols:
            opening = next(_records(symbol))
            generation = replace(opening.generation, source_identity="stream-" + symbol)
            recorder.record_input(symbol, "pump", public.BinanceGenerationStarted(generation), NOW)
        SQLiteTestnetAdmissionStore(database).request_stop(grid_id=None, requested_at=NOW)
        seal_testnet_journal(database, root, "opening-fixture", inputs["checkpoint"].generation_id)
    bundle = tmp_path / "testnet-bundle"
    report = build_bundle(root, bundle, origin="testnet", database=database,
                          build="sha256:" + "d" * 64)
    assert report == inspect_bundle(bundle)
    assert not report["complete"]
    for symbol in symbols:
        assert report["symbols"][symbol]["generation_id"] == "stream-" + symbol
        assert report["symbols"][symbol]["issues"]
