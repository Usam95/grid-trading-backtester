import json
import sqlite3
import threading
from datetime import datetime, timezone

import pytest

from gridlab.canonical.events import DomainTime
from gridlab.runtime import binance_public as public
from gridlab.runtime import campaign_capture as capture
from gridlab.runtime.hourly_capture import verified_lines
from gridlab.runtime.testnet_campaign_ingress import TestnetPrivateObservation as Observation

NOW = DomainTime(datetime(2026, 12, 23, 12, tzinfo=timezone.utc))


def test_large_public_budget_requires_explicit_opt_in(tmp_path):
    args = (tmp_path / "capture", public.BinancePublicMarketDataEnvironment.TESTNET, ("BTCUSDT",))
    default = capture.CampaignCapture(*args, clock=lambda: NOW)
    large = capture.CampaignCapture(*args, clock=lambda: NOW,
                                    max_public_bytes=capture.MAX_PUBLIC_CAMPAIGN_BYTES)
    assert default.max_public_bytes == capture.MAX_CAPTURE_BYTES
    assert large.max_public_bytes == capture.MAX_PUBLIC_CAMPAIGN_BYTES
    with pytest.raises(ValueError, match="budget"):
        capture.CampaignCapture(*args, clock=lambda: NOW,
                                max_public_bytes=capture.MAX_PUBLIC_CAMPAIGN_BYTES + 1)


def test_worker_failure_stops_peers_and_seals_incomplete(tmp_path):
    stopped = threading.Event()

    class BrokenCapture(capture.CampaignCapture):
        def _capture(self, symbol):
            if symbol == "BTCUSDT":
                raise OSError("private detail")
            assert self.stop.wait(2)
            return {"public_coverage_complete": False}

    instance = BrokenCapture(
        tmp_path / "capture",
        public.BinancePublicMarketDataEnvironment.TESTNET,
        ("BTCUSDT", "ETHUSDT"),
        clock=lambda: NOW,
        on_failure=stopped.set,
    )
    with pytest.raises(RuntimeError, match="capture failed"):
        with instance:
            assert stopped.wait(2)
    assert instance.failed.is_set()
    report = json.loads((tmp_path / "capture" / "public-coverage.json").read_text())
    assert report["BTCUSDT"] == {"public_coverage_complete": False, "error_type": "OSError"}
    with pytest.raises(ValueError, match="incomplete"):
        list(verified_lines(tmp_path / "capture" / "private-observations"))


def test_private_reason_and_boundary_reject_transport_material(tmp_path):
    class WaitingCapture(capture.CampaignCapture):
        def _capture(self, symbol):
            self.stop.wait(2)
            return {"public_coverage_complete": False}

    instance = WaitingCapture(
        tmp_path / "capture",
        public.BinancePublicMarketDataEnvironment.TESTNET,
        ("BTCUSDT",),
        clock=lambda: NOW,
    )
    with pytest.raises(RuntimeError, match="capture failed"):
        with instance:
            instance.record_private(Observation(NOW, reconciliation_required="signature=secret"))
    assert instance.failed.is_set()
    assert (
        list(verified_lines(tmp_path / "capture" / "private-observations", require_complete=False))
        == []
    )


def test_private_boundary_uses_observed_hour(tmp_path):
    class WaitingCapture(capture.CampaignCapture):
        def _capture(self, symbol):
            self.stop.wait(2)
            return {"public_coverage_complete": False}

    instance = WaitingCapture(
        tmp_path / "capture",
        public.BinancePublicMarketDataEnvironment.TESTNET,
        ("BTCUSDT",),
        clock=lambda: NOW,
    )
    with instance:
        instance.record_private_boundary(kind="gap", gap_id="a" * 32, observed_at=NOW)
    lines = list(verified_lines(tmp_path / "capture" / "private-observations"))
    assert json.loads(lines[0])["payload"]["observed_at"] == NOW.identity_payload()


def test_export_uses_durable_journal_clock_and_rejects_naive_time(tmp_path, monkeypatch):
    db = tmp_path / "journal.sqlite"
    with sqlite3.connect(db) as connection:
        connection.execute(
            "CREATE TABLE runtime_journal (item_json, transition_json, journal_fingerprint, committed_at, processing_sequence)"
        )
        connection.execute(
            "INSERT INTO runtime_journal VALUES (?, ?, ?, ?, ?)",
            ('{"value":1}', None, "fingerprint", NOW.identity_payload(), 1),
        )
    monkeypatch.setattr(capture, "_decode_ingress_item", lambda value: value)
    monkeypatch.setattr(capture, "encode_payload", lambda kind, value: value)
    monkeypatch.setattr(capture, "decode_payload", lambda kind, value: value)
    output = tmp_path / "export"
    assert capture.export_journal(db, output, testnet=False, hourly=True) == 1
    line = json.loads(next(verified_lines(output)))
    assert line["recorded_at"] == "2026-12-23T12:00:00+00:00"
    with sqlite3.connect(db) as connection:
        connection.execute("UPDATE runtime_journal SET committed_at = '2026-12-23T12:00:00'")
    with pytest.raises(ValueError, match="UTC"):
        capture.export_journal(db, tmp_path / "bad", testnet=False)
