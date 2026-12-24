"""Offline Ticket 182 Paper and Testnet export/download comparison."""

from dataclasses import replace
from pathlib import Path
import sys

import pytest

from gridlab.runtime import binance_public as public
from gridlab.runtime.campaign_capture import CampaignCapture, seal_testnet_journal
from gridlab.runtime.paired_capture import capture_writer
from gridlab.runtime.replay_bundle import inspect_bundle
from gridlab.runtime.testnet_opening_capture import write_testnet_opening_capture
from gridlab.runtime.testnet_shared_admission import SQLiteTestnetAdmissionStore
import fixture_exports

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "gridlab/tests"))
from test_ticket180_paired_capture import _records  # noqa: E402
from test_ticket180_testnet_opening import NOW as TESTNET_NOW, _inputs  # noqa: E402
from test_ticket182_bundle import campaign as make_paper_campaign  # noqa: E402


def _make_testnet_source(tmp_path):
    inputs = _inputs(tmp_path)
    database = tmp_path / "campaign.sqlite3"
    root = tmp_path / "testnet-capture"
    symbols = tuple(inputs["public_bars"])

    class RecordedCapture(CampaignCapture):
        def _capture(self, symbol):
            with capture_writer(root / symbol, "testnet", symbol, hourly=True) as write:
                for event in _records(symbol):
                    write(event)
            self.stop.wait(10)
            return {"public_coverage_complete": False}

    with RecordedCapture(root, public.BinancePublicMarketDataEnvironment.TESTNET,
                         symbols, clock=lambda: TESTNET_NOW) as recorder:
        write_testnet_opening_capture(root / "opening", **inputs)
        for symbol in symbols:
            opening = next(_records(symbol))
            generation = replace(opening.generation, source_identity="stream-" + symbol)
            recorder.record_input(symbol, "pump", public.BinanceGenerationStarted(generation),
                                  TESTNET_NOW)
        SQLiteTestnetAdmissionStore(database).request_stop(grid_id=None, requested_at=TESTNET_NOW)
        seal_testnet_journal(database, root, "opening-fixture", inputs["checkpoint"].generation_id)
    return root, database


def test_ticket182_downloads_match_actual_paper_and_testnet_fixture_bundles(tmp_path):
    paper_source = tmp_path / "paper-source"
    make_paper_campaign(paper_source)
    testnet_source, testnet_database = _make_testnet_source(tmp_path)
    output = tmp_path / "exports"
    testnet_build = "sha256:" + "d" * 64

    result = fixture_exports.exercise_exports(
        paper_source=paper_source, testnet_source=testnet_source,
        testnet_database=testnet_database, output=output, testnet_build=testnet_build,
    )

    assert result["qualification"] is False
    assert set(result["bundles"]) == {"paper", "testnet"}
    assert result["bundles"]["paper"]["origin"] == "production_public"
    assert result["bundles"]["testnet"]["origin"] == "testnet"
    assert all(item["source_matches_download"] for item in result["bundles"].values())
    assert result["bundles"]["paper"]["symbols"] == ["BTCUSDT", "ETHUSDT"]
    assert result["bundles"]["testnet"]["symbols"] == ["BTCUSDT", "ETHUSDT"]
    assert result["bundles"]["paper"]["identity"] != result["bundles"]["testnet"]["identity"]
    for name in ("paper", "testnet"):
        source = output / (name + "-bundle")
        downloaded = output / (name + "-download")
        assert inspect_bundle(downloaded, expected=inspect_bundle(source)["identity"])
        assert not list(downloaded.rglob("*.sqlite3"))


def test_missing_testnet_build_or_output_is_not_admitted(tmp_path):
    with pytest.raises(ValueError, match="release identity"):
        fixture_exports.exercise_exports(
            paper_source=tmp_path / "paper", testnet_source=tmp_path / "testnet",
            testnet_database=tmp_path / "campaign.sqlite3", output=tmp_path / "out",
            testnet_build="not-reviewed",
        )
